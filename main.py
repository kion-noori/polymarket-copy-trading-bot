"""
Polymarket copy-trading bot: watch a target wallet and mirror their trades with proportional sizing.
"""

from __future__ import annotations

import json
import fcntl
import math
import logging
import os
import time
from datetime import UTC, datetime

from config import (
    ALERT_WEBHOOK_URL,
    COPY_ORDER_TYPE,
    FUNDER_ADDRESS,
    MAX_LIVE_ORDER_ATTEMPTS,
    MAX_BUY_PRICE,
    MAX_PRICE_DEVIATION_VS_TARGET,
    MAX_SPREAD_FRACTION,
    MAX_TRADE_AGE_SEC,
    POLL_INTERVAL_SEC,
    PARTIAL_FALLBACK_ENABLED,
    PARTIAL_FALLBACK_FRACTION,
    PARTIAL_FALLBACK_MIN_NOTIONAL,
    PRICE_GUARD_APPLY_TO_SELL,
    PRICE_GUARD_ENABLED,
    RECONCILE_MIN_NOTIONAL,
    RECONCILE_ON_START,
    RECONCILE_SELL_ONLY,
    RECENT_TRADES_MAX_PAGES,
    RECENT_TRADES_PAGE_SIZE,
    REQUIRE_CLOB_BALANCE_FOR_SELL,
    SELL_SLIPPAGE_FRACTION,
    SKIP_COPY_WHEN_TARGET_VALUE_UNKNOWN,
    SLIPPAGE_FRACTION,
    STARTUP_MODE,
    TARGET_WALLET,
    TEST_MODE,
    validate_config,
)
import config
import copy_controls as controls
import manual_guard
import market_support
from data_api import DataAPIError, get_positions, get_portfolio_value, get_trades, trade_key
from executor import (
    get_bid_ask_prices,
    get_collateral_balance_usdc,
    get_conditional_token_balance_shares,
    get_current_price,
    get_order_execution,
    place_market_order,
    UnsupportedMarket, SourceDeadlinePassed,
)
from notifier import send_alert
import order_journal as journal
from risk_guards import is_group_too_old, is_trade_too_old, price_guard_allows, _parse_trade_timestamp_unix
from sizing import compute_my_notional, compute_my_sell_notional
from state import get_failure_count, is_already_seen, mark_seen, mark_seen_batch, note_live_order_failure as _note_failure

LOG_DIR = os.path.join(os.path.dirname(__file__), "logs")
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
TRADES_LOG_HEADER = "timestamp,side,outcome,market_title,notional_usd,price,shares,mode"
_cycle_buy_remaining = None
_cycle_nav = 0.0
_manual_observer_ok = True
_last_order_deferred = False


def _decision(trades, action, reason, **details):
    trades = trades if isinstance(trades, list) else [trades]
    for side in ('BUY', 'SELL'):
        source_ids = [trade_key(t) for t in trades if t['side'].upper() == side]
        if not source_ids:
            continue
        controls.record(source_ids, trades[0]['asset'], side, action, reason, **details)
        if action == 'deferred' and side == 'BUY':
            controls.defer(source_ids)


def note_live_order_failure(source_ids, max_attempts):
    # Cash/read deferrals are not failed exchange orders and must not trigger
    # the smaller fallback or permanently consume a source signal.
    return False if _last_order_deferred else _note_failure(source_ids, max_attempts)


def _pending_buy_budget():
    return sum(float(json.loads(row['request'])['notional_usd'])
                  for row in journal.active_orders()
                  if json.loads(row['request']).get('side') == 'BUY')


def _available_buy_cash():
    cash = get_collateral_balance_usdc()
    pending = _pending_buy_budget()
    available, reserve = controls.cash_budget(cash, _cycle_nav, pending)
    if _cycle_buy_remaining is not None:
        available = min(available, _cycle_buy_remaining)
    controls.set_meta('cash_snapshot', {'at': time.time(), 'cash': cash, 'nav': _cycle_nav,
                                       'reserve': reserve, 'pending_buy_budget': pending,
                                       'available_for_buy': available})
    return available


def _utc_now() -> datetime:
    """Timezone-aware UTC now for logs and filenames."""
    return datetime.now(UTC)


def _normalize_outcome(trade: dict) -> str:
    """Return YES, NO, or ? from trade's outcome or outcomeIndex."""
    out = trade.get("outcome") or trade.get("outcomeName") or ""
    if isinstance(out, str):
        u = out.upper().strip()
        if u in ("YES", "Y"): return "YES"
        if u in ("NO", "N"): return "NO"
        if u: return u[:3]  # e.g. "Yes" -> "YES" via slice
    idx = trade.get("outcomeIndex")
    if idx is not None:
        return "YES" if idx == 0 else "NO" if idx == 1 else "?"
    return "?"


def _append_trade_log(side: str, outcome: str, title: str, notional_usd: float, price: float, mode: str = "live") -> None:
    """Append one line to the daily trades CSV for a clear audit of what was bought/sold."""
    if price <= 0:
        return
    shares = notional_usd / price
    ts = _utc_now().strftime("%Y-%m-%d %H:%M:%S")
    raw = (title or "").strip()
    safe_title = raw.replace('"', '""')
    if "," in safe_title or "\n" in safe_title or '"' in raw:
        safe_title = f'"{safe_title}"'
    line = f"{ts},{side},{outcome},{safe_title},{notional_usd:.2f},{price:.4f},{shares:.4f},{mode}\n"
    log_path = os.path.join(LOG_DIR, f"trades_{_utc_now().strftime('%Y-%m-%d')}.csv")
    try:
        write_header = not os.path.isfile(log_path)
        with open(log_path, "a", encoding="utf-8") as f:
            if write_header:
                f.write(TRADES_LOG_HEADER + "\n")
            f.write(line)
    except OSError as e:
        logger.warning("Could not write trades log: %s", e)


def _setup_logging() -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    log_file = os.path.join(LOG_DIR, f"bot_{_utc_now().strftime('%Y-%m-%d')}.log")
    fmt = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATEFMT)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)


_setup_logging()
logger = logging.getLogger(__name__)


# Minimum net notional to place an order when catching up (avoid dust)
MIN_NET_NOTIONAL = 0.50

# Float tolerance when comparing CLOB share balance vs sell size
SELL_SHARES_EPSILON = 1e-6
MIN_EXECUTABLE_SELL_NOTIONAL = 0.10
MIN_EXECUTABLE_SELL_SHARES = 0.01


def _skip_sell_insufficient_shares(
    token_id: str,
    my_notional: float,
    worst_price: float,
) -> tuple[bool, float | None, float, float]:
    """
    Resolve executable SELL size from actual held shares.

    Returns:
    - skip: True only when we know there are effectively no shares to sell.
    - balance: conditional-token balance in shares, or None if unavailable.
    - need: desired shares based on mirrored target sizing.
    - executable_notional: capped notional we can actually sell at worst_price.

    If balance is unknown (None), caller attempts the original sell anyway.
    """
    if worst_price <= 0:
        return False, None, 0.0, 0.0
    need = my_notional / worst_price
    if need <= 0:
        return False, None, need, my_notional
    bal = get_conditional_token_balance_shares(token_id)
    if bal is None:
        return False, None, need, my_notional
    executable_shares = min(bal, need)
    executable_notional = executable_shares * worst_price
    if executable_shares <= SELL_SHARES_EPSILON:
        return True, bal, need, 0.0
    return False, bal, need, executable_notional


def _is_dust_sell(my_notional: float, worst_price: float) -> bool:
    if worst_price <= 0:
        return True
    sell_shares = my_notional / worst_price
    return (
        my_notional < MIN_EXECUTABLE_SELL_NOTIONAL
        or sell_shares < MIN_EXECUTABLE_SELL_SHARES
    )

# Theoretical portfolio (test mode only): simulate $500 and track PnL of "would have" trades
THEORETICAL_START = 500.0
_theoretical_cash = THEORETICAL_START
_theoretical_positions: dict[str, dict] = {}  # token_id -> {"shares": float, "entry_price": float}

# Throttle balance logging when idle: log every N-th poll if no new trades to mirror
_poll_count = 0
IDLE_LOG_EVERY_N_POLLS = 10
_startup_window_initialized = False
_startup_reconcile_done = False


def _apply_theoretical_trade(asset: str, side: str, notional: float, price: float) -> None:
    """Update simulated portfolio when we 'would place' a trade in test mode."""
    global _theoretical_cash, _theoretical_positions
    if price <= 0:
        return
    if side.upper() == "BUY":
        _theoretical_cash -= notional
        shares = notional / price
        if asset not in _theoretical_positions:
            _theoretical_positions[asset] = {"shares": 0.0, "entry_price": price}
        pos = _theoretical_positions[asset]
        total_cost = pos["shares"] * pos["entry_price"] + notional
        pos["shares"] += shares
        if pos["shares"] > 0:
            pos["entry_price"] = total_cost / pos["shares"]
    else:
        shares_sold = notional / price
        if asset not in _theoretical_positions:
            return  # Can't sell what we don't hold in simulated portfolio
        pos = _theoretical_positions[asset]
        pos["shares"] -= shares_sold
        if pos["shares"] <= 0:
            del _theoretical_positions[asset]
        _theoretical_cash += notional


def _log_theoretical_pnl() -> None:
    """Log theoretical equity and PnL (test mode, mark-to-market when possible)."""
    equity = _theoretical_cash
    for token_id, pos in list(_theoretical_positions.items()):
        shares = pos["shares"]
        if shares <= 0:
            continue
        current = get_current_price(token_id)
        price = current if current is not None else pos["entry_price"]
        equity += shares * price
    pnl = equity - THEORETICAL_START
    logger.info(
        "Theoretical PnL (fake $500): equity=$%.2f | PnL=$%.2f (%.1f%%)",
        equity,
        pnl,
        100.0 * pnl / THEORETICAL_START if THEORETICAL_START else 0,
    )


def _get_recent_trades() -> list[dict]:
    return get_trades(limit=RECENT_TRADES_PAGE_SIZE, max_pages=RECENT_TRADES_MAX_PAGES)


def _refresh_pending_orders() -> None:
    if TEST_MODE:
        return
    changed = False
    for row in journal.active_orders():
        if not row["order_id"]:
            logger.error("Uncertain submission for %s; asset blocked until reviewed (intent %s)",
                         row["asset"][:16], row["intent_id"][:16])
            send_alert("uncertain_order", f"Review uncertain submission {row['intent_id']}; no automatic repost")
            continue
        try:
            status, fills = get_order_execution(row["order_id"], json.loads(row["response"]))
        except Exception:
            logger.warning("Order %s fill confirmation unavailable; keeping pending", row["order_id"])
            continue
        if status != "pending":
            journal.update(row["intent_id"], status, fills=fills)
            changed = True
            logger.info("Order confirmed: orderID=%s state=%s filled_shares=%.6f",
                        row["order_id"], status, sum(fill["shares"] for fill in fills))
            request = json.loads(row['request'])
            controls.record(request['source_ids'], row['asset'], request['side'], status, 'exchange_' + status,
                            order_id=row['order_id'], filled_shares=sum(fill['shares'] for fill in fills))
    if changed:
        journal.export_fills(LOG_DIR)


def _place_one(
    asset: str, condition_id: str, side: str, my_notional: float, worst_price: float,
    title: str, outcome: str = "?", order_type: str | None = None, *,
    reference_price: float | None = None, source_ids: list[str] | None = None, context: dict | None = None,
) -> bool:
    """Reserve a durable intent before posting; acceptance is not a confirmed fill.

    True means the intent is reserved/handled; pending or uncertain orders are
    reconciled separately and cannot be posted twice. No-fill FAK is terminal;
    partial fills are accepted without automatically chasing the remainder.
    """
    global _last_order_deferred, _cycle_buy_remaining, _manual_observer_ok
    _last_order_deferred = False
    reference_price = reference_price or worst_price
    if PRICE_GUARD_ENABLED and MAX_PRICE_DEVIATION_VS_TARGET > 0:
        if side == 'BUY':
            worst_price = min(worst_price, reference_price * (1 + MAX_PRICE_DEVIATION_VS_TARGET))
        elif PRICE_GUARD_APPLY_TO_SELL:
            worst_price = max(worst_price, reference_price * (1 - MAX_PRICE_DEVIATION_VS_TARGET))
    shares = my_notional / reference_price
    logger.info("Trade: %s %s | %s | requested $%.2f, ~%.6f shares, price limit %.4f",
                side, outcome, title or "Unknown market", my_notional, shares, worst_price)
    if TEST_MODE:
        _append_trade_log(side, outcome, title or "", my_notional, reference_price, mode="test")
        _apply_theoretical_trade(asset, side, my_notional, reference_price)
        return True
    source_ids = source_ids or [f"reconcile:{asset}:{shares:.8f}"]
    if side == 'BUY':
        _manual_observer_ok = manual_guard.refresh(force=True)
        if controls.paused(asset):
            controls.record(source_ids, asset, side, 'skipped', 'manual_exit_pause')
            return True
        try:
            available = _available_buy_cash()
        except Exception:
            available = None
        if not _manual_observer_ok or available is None or available + 1e-8 < my_notional:
            reason = 'manual_observer_unavailable' if not _manual_observer_ok else (
                'cash_read_unavailable' if available is None else 'insufficient_spendable_cash')
            controls.defer(source_ids)
            controls.record(source_ids, asset, side, 'deferred', reason,
                            requested=my_notional, available=available)
            logger.info('BUY deferred (%s): requested $%.2f, available %s | %s', reason,
                        my_notional, available, title[:80])
            if reason == 'insufficient_spendable_cash':
                send_alert('low_cash', 'Copied BUY deferred: insufficient cash after pending orders and configured reserve')
            _last_order_deferred = True
            return False
    request = {"asset": asset, "condition_id": condition_id, "side": side,
               "notional_usd": my_notional, "shares": shares if side == "SELL" else None,
               "limit_price": worst_price, "reference_price": reference_price,
               "source_ids": source_ids, "title": title, "outcome": outcome,
               "order_type": order_type or COPY_ORDER_TYPE, "copy_context": context or {}}
    key, previous = journal.reserve(request)
    if previous:
        return previous["intent_id"] == key
    try:
        response = place_market_order(token_id=asset, condition_id=condition_id, side=side,
                                      notional_usd=my_notional, worst_price=worst_price,
                                      order_type=request["order_type"], shares=request["shares"],
                                      submit_before=(context or {}).get('submit_before'))
    except SourceDeadlinePassed:
        journal.update(key, 'rejected', response={'errorMsg': 'Source deadline passed before POST'})
        controls.record(source_ids, asset, side, 'deferred', 'deadline_before_post')
        _last_order_deferred = True
        return False
    except UnsupportedMarket as exc:
        journal.update(key, 'rejected', response={'errorMsg': str(exc)})
        controls.record(source_ids, asset, side, 'skipped', 'unsupported_market', title=title)
        logger.warning('Copy skipped: ordinary market metadata unavailable | %s', title[:80])
        return True
    except Exception as exc:
        journal.update(key, "rejected", response={"errorMsg": str(exc)})
        logger.warning("Order preparation failed: %s", exc)
        controls.record(source_ids, asset, side, 'rejected', 'preparation_error', error=str(exc)[:250])
        return False
    if response and response.get("success") is not False and response.get("status") != "rejected" and response.get("orderID"):
        journal.update(key, "pending", response=response)
        logger.info("Order submitted: orderID=%s status=%s; awaiting confirmed fills",
                    response["orderID"], response.get("status"))
        _refresh_pending_orders()
        if side == 'BUY' and _cycle_buy_remaining is not None:
            _cycle_buy_remaining = max(0.0, _cycle_buy_remaining - my_notional)
        controls.record(source_ids, asset, side, 'submitted', 'exchange_submitted', order_id=response['orderID'])
        return True
    if response and (response.get("success") is False or response.get("status") == "rejected"):
        journal.update(key, "rejected", response=response)
        logger.warning("Order rejected; eligible for bounded retry")
        controls.record(source_ids, asset, side, 'rejected', 'exchange_rejected', error=str(response.get('errorMsg', ''))[:250])
        return False
    journal.update(key, "unknown", response=response or {"status": "unknown"})
    if side == 'BUY' and _cycle_buy_remaining is not None:
        _cycle_buy_remaining = max(0.0, _cycle_buy_remaining - my_notional)
    controls.record(source_ids, asset, side, 'unknown', 'submission_unknown')
    send_alert("uncertain_order", f"Submission {key} has unknown outcome; automatic repost blocked")
    return True


def _fallback_partial_notional(my_notional: float) -> float:
    """Return a smaller BUY notional for the last-chance rescue attempt."""
    if not PARTIAL_FALLBACK_ENABLED or my_notional <= 0:
        return 0.0
    rescue = my_notional * PARTIAL_FALLBACK_FRACTION
    rescue = max(PARTIAL_FALLBACK_MIN_NOTIONAL, rescue)
    # Keep this strictly smaller than the original size so it is a true fallback.
    if rescue >= my_notional:
        return 0.0
    return rescue


def _try_partial_fallback_buy(
    asset: str,
    condition_id: str,
    my_notional: float,
    worst_price: float,
    title: str,
    outcome: str,
    context_label: str,
    source_ids: list[str] | None = None,
    reference_price: float | None = None, context: dict | None = None,
) -> bool:
    rescue_notional = _fallback_partial_notional(my_notional)
    if config.MIN_NOTIONAL_MODE == "accumulate" and rescue_notional < config.MIN_NOTIONAL:
        return False
    if rescue_notional <= 0:
        return False
    logger.warning(
        "%s full-size BUY failed after %s attempts; trying smaller fallback order: $%.2f -> $%.2f | %s",
        context_label,
        MAX_LIVE_ORDER_ATTEMPTS,
        my_notional,
        rescue_notional,
        ((title or "").strip() or "Unknown market")[:80],
    )
    return _place_one(
        asset,
        condition_id,
        "BUY",
        rescue_notional,
        worst_price,
        title,
        outcome=outcome,
        source_ids=source_ids,
        reference_price=reference_price, context=context,
    )


def _pre_trade_allows(
    asset: str,
    side: str,
    reference_price: float,
    trade_or_group: dict | list,
) -> tuple[bool, str]:
    """
    Max-age and price-vs-target checks. trade_or_group is one trade dict or list for catch-up.
    Extra API: get_current_price when PRICE_GUARD_ENABLED.
    """
    if isinstance(trade_or_group, list):
        if is_group_too_old(trade_or_group, float(MAX_TRADE_AGE_SEC)):
            return False, f"group older than MAX_TRADE_AGE_SEC ({MAX_TRADE_AGE_SEC}s)"
    else:
        if is_trade_too_old(trade_or_group, float(MAX_TRADE_AGE_SEC)):
            return False, f"trade older than MAX_TRADE_AGE_SEC ({MAX_TRADE_AGE_SEC}s)"
    current: float | None = None
    need_current_price = side.upper() == "BUY" or (
        PRICE_GUARD_ENABLED
        and MAX_PRICE_DEVIATION_VS_TARGET > 0
        and (side.upper() != "SELL" or PRICE_GUARD_APPLY_TO_SELL)
    )
    if side.upper() == "BUY" and MAX_SPREAD_FRACTION > 0:
        bid, ask = get_bid_ask_prices(asset)
        if bid is None or ask is None or bid > ask:
            return False, "defer: spread quote unavailable"
        current = (bid + ask) / 2
        spread = (ask - bid) / current
        if spread > MAX_SPREAD_FRACTION:
            return False, f"spread {spread:.1%} > MAX_SPREAD_FRACTION ({MAX_SPREAD_FRACTION:.1%})"
    elif need_current_price:
        current = get_current_price(asset)
    if need_current_price and current is None:
        return False, "defer: live price unavailable"
    if side.upper() == "BUY" and current >= MAX_BUY_PRICE:
        return False, f"buy price {current:.4f} >= MAX_BUY_PRICE ({MAX_BUY_PRICE:.4f})"
    if (
        PRICE_GUARD_ENABLED
        and MAX_PRICE_DEVIATION_VS_TARGET > 0
        and (side.upper() != "SELL" or PRICE_GUARD_APPLY_TO_SELL)
    ):
        ok, detail = price_guard_allows(
            side, reference_price, current, MAX_PRICE_DEVIATION_VS_TARGET
        )
        if not ok:
            return False, detail
    return True, ""


def _log_portfolio_line(
    my_value: float,
    target_value: float,
    raw_bankroll: float,
    position_value: float,
    cash_usdc: float | None,
    idle_suffix: str = "",
) -> None:
    """Log portfolio; when we have real bankroll data, show positions + CLOB cash breakdown."""
    tail = idle_suffix
    if cash_usdc is None:
        logger.warning("Cash read unavailable. Held positions valued at $%.2f. BUYs deferred.", position_value)
        return
    if raw_bankroll > 0:
        logger.info(
            "Portfolio: me=$%.2f (positions $%.2f + CLOB cash $%.2f)%s | target=$%.2f",
            my_value,
            position_value,
            cash_usdc,
            tail,
            target_value,
        )
    else:
        logger.info("Portfolio: me=$%.2f%s | target=$%.2f", my_value, tail, target_value)


def _maybe_reconcile_positions_on_start(my_value: float, target_value: float) -> None:
    """One-time startup reconciliation to sell excess holdings versus the target's current book."""
    global _startup_reconcile_done
    if _startup_reconcile_done or not RECONCILE_ON_START or TEST_MODE:
        _startup_reconcile_done = True
        return
    if not RECONCILE_SELL_ONLY:
        logger.warning("Startup reconcile is enabled, but buy-side reconciliation is not implemented; skipping")
        return
    if my_value <= 0 or target_value <= 0:
        logger.warning(
            "Startup reconcile skipped: invalid sizing inputs (my_value=$%.2f, target_value=$%.2f)",
            my_value,
            target_value,
        )
        return
    target_positions = get_positions(TARGET_WALLET)
    my_positions = get_positions(FUNDER_ADDRESS)
    _startup_reconcile_done = True
    if not my_positions:
        logger.info("Startup reconcile: no current positions to compare")
        return
    if not target_positions:
        logger.warning("Startup reconcile: target positions unavailable; not flattening blindly")
        return

    target_by_asset: dict[str, dict] = {}
    for pos in target_positions:
        asset = pos.get("asset")
        if asset:
            target_by_asset[asset] = pos

    ratio = my_value / target_value if target_value > 0 else 0.0
    reconcile_count = 0

    for pos in my_positions:
        asset = pos.get("asset")
        condition_id = pos.get("conditionId") or pos.get("condition_id")
        title = pos.get("title", "")
        outcome = _normalize_outcome(pos)
        if not asset or not condition_id:
            continue
        try:
            my_size = float(pos.get("size", 0) or 0)
        except (TypeError, ValueError):
            continue
        if my_size <= SELL_SHARES_EPSILON:
            continue

        target_pos = target_by_asset.get(asset)
        try:
            target_size = float(target_pos.get("size", 0) or 0) if target_pos else 0.0
        except (TypeError, ValueError):
            target_size = 0.0
        desired_shares = max(0.0, target_size * ratio)
        excess_shares = my_size - desired_shares
        if excess_shares <= SELL_SHARES_EPSILON:
            continue

        cur_price = pos.get("curPrice")
        try:
            price = float(cur_price) if cur_price is not None else 0.0
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            current = get_current_price(asset)
            price = current if current is not None else 0.0
        if price <= 0:
            logger.warning("Startup reconcile: no usable price for %s; skipping", asset[:16])
            continue

        excess_market_value = excess_shares * price
        if excess_market_value < RECONCILE_MIN_NOTIONAL:
            logger.info(
                "Startup reconcile: skip dust excess $%.4f / %.6f shares | %s",
                excess_market_value,
                excess_shares,
                (title or "Unknown")[:60],
            )
            continue

        worst_price = max(0.01, price * (1 - SELL_SLIPPAGE_FRACTION))
        if journal.asset_pending(asset):
            continue
        order_notional = excess_shares * price
        skip_sell, have_shares, need_shares, sell_notional = _skip_sell_insufficient_shares(
            asset, order_notional, price
        )
        if skip_sell:
            logger.info(
                "Startup reconcile: skip %s (no CLOB shares: have %.6f, need %.6f)",
                asset[:16],
                have_shares if have_shares is not None else 0.0,
                need_shares,
            )
            continue
        if sell_notional <= 0:
            continue
        if _is_dust_sell(sell_notional, price):
            logger.info(
                "Startup reconcile: skip SELL dust remainder: $%.4f / %.6f shares | %s",
                sell_notional,
                sell_notional / price if price > 0 else 0.0,
                (title or "Unknown")[:60],
            )
            continue

        logger.info(
            "Startup reconcile: SELL excess %.6f shares (market value ~$%.2f, order notional $%.2f) | desired %.6f, have %.6f | %s",
            sell_notional / price if price > 0 else 0.0,
            excess_market_value,
            sell_notional,
            desired_shares,
            my_size,
            (title or "Unknown")[:60],
        )
        if _place_one(
            asset,
            condition_id,
            "SELL",
            sell_notional,
            worst_price,
            title,
            outcome=outcome,
            order_type="FAK",
            reference_price=price,
        ):
            reconcile_count += 1

    logger.info("Startup reconcile complete: %s sell order(s) submitted", reconcile_count)


def run_once() -> None:
    """Poll target trades, mirror any new ones with proportional sizing."""
    global _poll_count, _startup_window_initialized, _cycle_buy_remaining, _cycle_nav, _manual_observer_ok
    _poll_count += 1

    _refresh_pending_orders()
    feed_started_at = time.time()
    trades = _get_recent_trades()
    received_at = time.time()
    unseen = [t for t in trades if trade_key(t) and not is_already_seen(trade_key(t))]
    retired_buys = controls.observe_sources([(trade_key(t), _parse_trade_timestamp_unix(t)) for t in unseen], received_at)
    if unseen or _poll_count % IDLE_LOG_EVERY_N_POLLS == 1:
        controls.set_meta('feed_timing', {'received_at': received_at,
                          'request_seconds': max(0, received_at - feed_started_at), 'unseen': len(unseen)})
    _manual_observer_ok = manual_guard.refresh()
    market_support.refresh_registry()
    if not unseen and _startup_reconcile_done and _poll_count % IDLE_LOG_EVERY_N_POLLS != 1:
        return

    # Data API /value = mark-to-market of open positions only (0 if no positions).
    # CLOB collateral = USDC cash available for trading — both matter for bankroll sizing.
    position_value = get_portfolio_value(FUNDER_ADDRESS)
    try:
        cash_usdc = get_collateral_balance_usdc()
    except RuntimeError:
        cash_usdc = None
    raw_bankroll = position_value + (cash_usdc or 0.0)
    my_value = raw_bankroll
    _cycle_nav = raw_bankroll
    pending_budget = _pending_buy_budget() if not TEST_MODE else 0
    _cycle_buy_remaining, reserve = controls.cash_budget(cash_usdc or 0.0, raw_bankroll, pending_budget)
    controls.set_meta('cash_snapshot', {'at': time.time(), 'cash': cash_usdc, 'nav': raw_bankroll if cash_usdc is not None else None,
                                       'reserve': reserve, 'pending_buy_budget': pending_budget,
                                       'available_for_buy': _cycle_buy_remaining})
    target_value = get_portfolio_value(TARGET_WALLET)
    if my_value <= 0 and TEST_MODE:
        my_value = 500.0  # placeholder for sizing and theoretical PnL
        if _poll_count == 1:
            logger.info("Test mode: using placeholder portfolio value $500 (actual value 0 or unknown)")

    if my_value <= 0 and not TEST_MODE and cash_usdc is not None:
        logger.warning("My portfolio value is 0 or unknown; skipping execution")
        return

    if cash_usdc is not None:
        _maybe_reconcile_positions_on_start(my_value, target_value)
    if target_value <= 0:
        logger.warning("Target position value is zero; deferring copies without consuming source trades")
        return

    if not trades:
        # No trades at all: log balance only every N-th poll to avoid log spam
        if _poll_count % IDLE_LOG_EVERY_N_POLLS == 1:
            _log_portfolio_line(my_value, target_value, raw_bankroll, position_value, cash_usdc, " (no new trades)")
            if TEST_MODE:
                _log_theoretical_pnl()
        return

    # Collect unseen trades and group by asset (same market/token)
    unseen_by_asset: dict[str, list[dict]] = {}
    for trade in unseen:
        tx_hash = trade_key(trade)
        if not tx_hash or is_already_seen(tx_hash):
            continue
        if tx_hash in retired_buys:
            mark_seen(tx_hash)
            continue
        if not TEST_MODE and journal.source_handled(tx_hash):
            # Recover a submission committed before the JSON seen-state update.
            mark_seen(tx_hash)
            continue
        side = (trade.get("side") or "").upper()
        if side not in ("BUY", "SELL"):
            continue
        try:
            size = float(trade.get("size", 0))
            price = float(trade.get("price", 0))
        except (TypeError, ValueError):
            continue
        if size <= 0 or price <= 0:
            continue
        asset = trade.get("asset")
        condition_id = trade.get("conditionId") or trade.get("condition_id")
        if not asset or not condition_id:
            continue
        unsupported = market_support.unsupported_reason(trade)
        if unsupported:
            _decision(trade, 'skipped', unsupported)
            mark_seen(tx_hash)
            logger.info('Copy skipped (%s): %s', unsupported, trade.get('title', '')[:80])
            continue
        if side == 'BUY' and controls.deferred_expired(tx_hash):
            _decision(trade, 'skipped', 'deferral_expired')
            mark_seen(tx_hash)
            continue
        if side == 'BUY' and controls.paused(asset):
            _decision(trade, 'skipped', 'manual_exit_pause')
            mark_seen(tx_hash)
            continue
        unseen_by_asset.setdefault(asset, []).append(trade)

    if STARTUP_MODE == "live_safe" and not _startup_window_initialized:
        boot_hashes = [
            trade_key(t)
            for group in unseen_by_asset.values()
            for t in group
            if (trade_key(t))
        ]
        if boot_hashes:
            mark_seen_batch(boot_hashes)
            logger.info(
                "Startup live-safe mode: marked %s visible trade(s) seen; only future trades will be mirrored",
                len(boot_hashes),
            )
            send_alert(
                "startup_live_safe",
                f"Startup live-safe mode skipped {len(boot_hashes)} visible trade(s); bot will mirror only new trades.",
            )
        _startup_window_initialized = True
        return
    _startup_window_initialized = True

    # When we have new trades to mirror, always log balance. When idle (all seen), only every N-th poll.
    should_log_balance = len(unseen_by_asset) > 0 or _poll_count % IDLE_LOG_EVERY_N_POLLS == 1
    if should_log_balance:
        _log_portfolio_line(my_value, target_value, raw_bankroll, position_value, cash_usdc)
        if TEST_MODE:
            _log_theoretical_pnl()
    if len(unseen_by_asset) == 0:
        # All trades already seen; nothing to mirror this poll
        return

    target_positions = {}
    for group in unseen_by_asset.values():
        _copy_group(group, my_value, target_value, target_positions, cash_usdc is not None)


def _notional_cap(my_value):
    cap = my_value * config.MAX_PCT_PER_TRADE
    return min(cap, config.MAX_TRADE_USD) if config.MAX_TRADE_USD > 0 else cap


def _accumulated_buy(group, keys, my_value, context):
    observations = context['sources']
    asset = group[0]['asset']
    expired = [r['source'] for r in observations
               if time.time() >= r['observed_at'] + config.CASH_DEFERRAL_SEC]
    if expired:
        controls.record(expired, asset, 'BUY', 'skipped', 'deferral_expired')
        mark_seen_batch(expired)
        return None
    context['submit_before'] = min(r['observed_at'] for r in observations) + config.CASH_DEFERRAL_SEC
    cap = _notional_cap(my_value)
    notional = min(cap, sum(r['initial_budget'] for r in observations))
    if cap < config.MIN_NOTIONAL:
        _decision(group, 'skipped', 'cap_below_minimum')
        mark_seen_batch(keys)
        return None
    if notional < config.MIN_NOTIONAL:
        _decision(group, 'deferred', 'accumulating_buy', proportional_budget=notional)
        return None
    return notional


def _copy_group(group, my_value, target_value, target_positions, cash_available):
    asset = group[0]['asset']
    if not TEST_MODE and journal.asset_pending(asset):
        _decision(group, 'deferred', 'pending_asset_order')
        return
    buys = [t for t in group if t['side'].upper() == 'BUY']
    sells = [t for t in group if t['side'].upper() == 'SELL']
    if buys and sells:
        if not config.MIXED_CATCHUP_EXITS:
            _decision(group, 'skipped', 'mixed_catchup')
            mark_seen_batch([trade_key(t) for t in group])
            return
        controls.offset_mixed_buys([(trade_key(t), float(t['size'])) for t in buys],
                                   [(trade_key(t), float(t['size'])) for t in sells])
        _decision(buys, 'skipped', 'mixed_catchup_buy')
        mark_seen_batch([trade_key(t) for t in buys])
        group = sells

    side = group[0]['side'].upper()
    if side == 'BUY' and not cash_available:
        _decision(group, 'deferred', 'cash_read_unavailable')
        return
    if my_value <= 0:
        _decision(group, 'deferred', 'valuation_unavailable')
        return
    keys = [trade_key(t) for t in group]
    total_shares = sum(float(t['size']) for t in group)
    notionals = {trade_key(t): float(t['size']) * float(t['price']) for t in group}
    target_notional = sum(notionals.values())
    reference = target_notional / total_shares
    ratio = my_value * config.SIZE_MULTIPLIER / target_value
    observations = controls.source_context(keys, {k: n * ratio for k, n in notionals.items()})
    context = {'sources': observations, 'target_notional': target_notional,
               'account_nav': my_value, 'target_position_value': target_value,
               'size_multiplier': config.SIZE_MULTIPLIER, 'reference_price': reference}
    mixed_exit = any(r['remaining_sell'] is not None for r in observations)
    if mixed_exit:
        quantities = [r['remaining_sell'] if r['remaining_sell'] is not None else float(t['size'])
                      for t, r in zip(group, observations)]
        total_shares = sum(quantities)
        if total_shares <= SELL_SHARES_EPSILON:
            _decision(group, 'skipped', 'mixed_catchup_offset')
            mark_seen_batch(keys)
            return
        target_notional = sum(n * float(t['price']) for t, n in zip(group, quantities))
        reference = target_notional / total_shares
        context.update(net_target_shares=total_shares, target_notional=target_notional,
                       reference_price=reference)
    if side == 'BUY' and config.MIN_NOTIONAL_MODE == 'accumulate':
        notional = _accumulated_buy(group, keys, my_value, context)
        if notional is None:
            return
    elif side == 'BUY':
        notional = compute_my_notional(target_notional, my_value, target_value)
        if len(group) > 1 and target_notional < MIN_NET_NOTIONAL:
            notional = 0
    else:
        notional = compute_my_sell_notional(target_notional, my_value, target_value)

    if notional <= 0:
        _decision(group, 'skipped', 'size_zero')
        mark_seen_batch(keys)
        return
    ok, reason = _pre_trade_allows(asset, side, reference, group)
    if not ok:
        defer = reason.startswith('defer:')
        _decision(group, 'deferred' if defer else 'skipped',
                  'quote_unavailable' if defer else 'price_or_age_guard', detail=reason)
        if not defer:
            mark_seen_batch(keys)
        return

    if side == 'SELL':
        limit = max(0.01, reference * (1 - SELL_SLIPPAGE_FRACTION))
        if not TEST_MODE and (REQUIRE_CLOB_BALANCE_FOR_SELL or len(sells) > 1 or
                              config.MIXED_CATCHUP_EXITS or config.POSITION_FRACTION_EXITS):
            held = get_conditional_token_balance_shares(asset)
            if held is None:
                _decision(group, 'deferred', 'sell_balance_unavailable')
                return
            if held <= SELL_SHARES_EPSILON:
                _decision(group, 'skipped', 'sell_no_shares')
                mark_seen_batch(keys)
                return
            if config.POSITION_FRACTION_EXITS and not mixed_exit:
                post_size = _target_size_after_sale(target_positions, asset, observations)
                if post_size is not None:
                    fraction = total_shares / (post_size + total_shares)
                    notional = min(held * fraction * reference, _notional_cap(my_value))
                    context.update(target_post_shares=post_size, exit_fraction=fraction)
            context['held_shares'] = held
            notional = min(notional, held * reference)
            if _is_dust_sell(notional, reference):
                _decision(group, 'skipped', 'sell_dust')
                mark_seen_batch(keys)
                return
    else:
        failures = max(get_failure_count(k) for k in keys)
        limit = min(MAX_BUY_PRICE, reference * (1 + SLIPPAGE_FRACTION) + min(.05, .02 * failures))

    trade = group[-1]
    condition = trade.get('conditionId') or trade['condition_id']
    title = trade.get('title', '')
    outcome = _normalize_outcome(trade)
    kwargs = dict(reference_price=reference, source_ids=keys, context=context)
    if _place_one(asset, condition, side, notional, limit, title, outcome, **kwargs):
        mark_seen_batch(keys)
    elif MAX_LIVE_ORDER_ATTEMPTS > 0 and note_live_order_failure(keys, MAX_LIVE_ORDER_ATTEMPTS):
        if side == 'BUY' and _try_partial_fallback_buy(
                asset, condition, notional, limit, title, outcome, 'Copy', **kwargs):
            mark_seen_batch(keys)
        elif not _last_order_deferred:
            _decision(group, 'skipped', 'retry_exhausted')
            mark_seen_batch(keys)
            send_alert('live_order_give_up', 'Copy retry limit reached. Inspect the order journal.')


def _target_size_after_sale(cache, asset, observations):
    if not cache:
        try:
            cache['rows'] = {r['asset']: r for r in get_positions(TARGET_WALLET)}
        except (DataAPIError, KeyError, ValueError):
            cache['rows'] = {}
    position = cache['rows'].get(asset)
    latest_source_at = max((r['source_at'] or 0 for r in observations), default=0)
    if not position or not latest_source_at:
        return None
    try:
        size = float(position['size'])
        last_event = float(position['last_event_at'])
    except (KeyError, TypeError, ValueError):
        return None
    return size if math.isfinite(size) and size >= 0 and last_event == latest_source_at else None


def main() -> None:
    # A second local process must not post against the same state/journal.
    os.makedirs(os.path.join(os.path.dirname(__file__), "state"), exist_ok=True)
    lock = open(os.path.join(os.path.dirname(__file__), "state", "bot.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Another bot process is already running in this checkout")
    errors = validate_config()
    if errors:
        for e in errors:
            logger.error("Config: %s", e)
        raise SystemExit(1)

    logger.info(
        "Starting copy-trading: target=%s, poll_interval=%ds%s",
        TARGET_WALLET[:10] + "..." if len(TARGET_WALLET) > 10 else TARGET_WALLET,
        POLL_INTERVAL_SEC,
        " [TEST MODE - no orders placed]" if TEST_MODE else "",
    )
    logger.info(
        "Risk: price_guard=%s (sell=%s) max_dev=%.0f%% | buy_slip=%.0f%% sell_slip=%.0f%% | max_trade_age=%ss | skip_unknown_target=%s | max_live_order_attempts=%s | require_clob_shares_for_sell=%s",
        PRICE_GUARD_ENABLED,
        PRICE_GUARD_APPLY_TO_SELL,
        100.0 * MAX_PRICE_DEVIATION_VS_TARGET,
        100.0 * SLIPPAGE_FRACTION,
        100.0 * SELL_SLIPPAGE_FRACTION,
        MAX_TRADE_AGE_SEC if MAX_TRADE_AGE_SEC > 0 else "off",
        SKIP_COPY_WHEN_TARGET_VALUE_UNKNOWN,
        MAX_LIVE_ORDER_ATTEMPTS if MAX_LIVE_ORDER_ATTEMPTS > 0 else "unlimited",
        REQUIRE_CLOB_BALANCE_FOR_SELL,
    )
    logger.info(
        "Late-entry controls: startup_mode=%s | recent_window=%sx%s | max_buy_price=%.2f | max_spread=%s | alerts=%s",
        STARTUP_MODE,
        RECENT_TRADES_MAX_PAGES,
        RECENT_TRADES_PAGE_SIZE,
        MAX_BUY_PRICE,
        f"{100.0 * MAX_SPREAD_FRACTION:.0f}%%" if MAX_SPREAD_FRACTION > 0 else "off",
        bool(ALERT_WEBHOOK_URL),
    )
    logger.info('Copy controls: reserve=%.1f%% / $%.2f | BUY delay expiry=%ss | external-sale protection=%s',
                100 * config.CASH_RESERVE_FRACTION, config.CASH_RESERVE_USD,
                config.CASH_DEFERRAL_SEC, config.MANUAL_EXIT_PROTECTION)
    while True:
        try:
            run_once()
            controls.set_meta('last_cycle', {'at': time.time(), 'ok': True})
        except Exception as e:
            logger.exception("Poll cycle error: %s", e)
            controls.set_meta('last_cycle', {'at': time.time(), 'ok': False, 'error_type': type(e).__name__})
            send_alert('poll_cycle_error', 'Bot polling cycle failed; inspect the service logs')
        time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    main()
