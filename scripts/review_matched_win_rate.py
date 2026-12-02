"""Compare wallet outcomes on fully closed, journal-linked copied entry tokens."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import FUNDER_ADDRESS, TARGET_WALLET
from data_api import _pages


def load_closed(wallet, conditions):
    rows = []
    for start in range(0, len(conditions), 20):
        rows.extend(_pages("positions", {
            "user": wallet, "status": "CLOSED", "limit": 100,
            "condition": ",".join(conditions[start:start + 20]),
        }, max_pages=100))
    return rows


def compare(review, assets, closed, wallets):
    by_wallet = {}
    for name, wallet in wallets.items():
        indexed = {}
        for row in closed[name]:
            token = row["token_id"]
            if (row["proxy_wallet"].lower() != wallet.lower() or token not in assets
                    or row["status"] != "CLOSED"):
                continue
            if token in indexed:
                raise ValueError("Duplicate closed token for the same wallet")
            indexed[token] = row
        by_wallet[name] = indexed

    matched = by_wallet["target"].keys() & by_wallet["mine"].keys()
    outcomes = Counter()
    for token in matched:
        pair = [by_wallet[name][token] for name in ("target", "mine")]
        if not all(row["first_entry_at"] is not None and row["last_event_at"] is not None
                   and review["start"] <= row["first_entry_at"] <= row["last_event_at"] <= review["end"]
                   and row["current_size"] == 0 and row["realized_pnl"] is not None for row in pair):
            continue
        pnl = [Decimal(str(row["realized_pnl"])) for row in pair]
        if not all(value.is_finite() for value in pnl):
            continue
        target, mine = ["win" if value > 0 else "loss" if value < 0 else "flat" for value in pnl]
        outcomes[(target, mine)] += 1
    count = sum(outcomes.values())
    return {
        "confirmed_copied_entry_tokens": len(assets), "closed_on_both_wallets": len(matched),
        "eligible_pairs": count,
        "target_wins": sum(n for (t, m), n in outcomes.items() if t == "win"),
        "operator_wins": sum(n for (t, m), n in outcomes.items() if m == "win"),
        "outcome_pairs": {f"target_{t}_operator_{m}": n for (t, m), n in sorted(outcomes.items())},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path, help="JSON produced by review_performance.py with a live journal")
    parser.add_argument("--closed-snapshot", type=Path, help="Optional saved target/mine arrays of CLOSED rows")
    args = parser.parse_args()
    review = json.loads(args.review.read_text())
    wallets = {"target": TARGET_WALLET, "mine": FUNDER_ADDRESS}
    assets = {r["asset"] for r in review["comparisons"] if r["side"] == "BUY" and r["status"] == "filled"}
    conditions = sorted({r["conditionId"] for r in review["raw_target_trades"] if r["asset"] in assets})
    for name, field in (("target", "raw_target_trades"), ("mine", "raw_my_trades")):
        if not wallets[name] or (assets and not any(
                r["proxy_wallet"].lower() == wallets[name].lower() for r in review[field])):
            parser.error(f"Configured {name} wallet does not match the activity review")
    closed = (json.loads(args.closed_snapshot.read_text()) if args.closed_snapshot else
              {name: load_closed(wallet, conditions) for name, wallet in wallets.items()})
    print(json.dumps(compare(review, assets, closed, wallets), indent=2))


if __name__ == "__main__":
    main()
