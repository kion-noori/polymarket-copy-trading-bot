# Trading bot history and improvement review

Reviewed December 2, 2026, approximately 5:35–5:43 PM America/New_York. The bot is operational, but its copying fidelity still has substantial problems: minimum BUY sizing amplifies small source trades, cash shortages exclude later entries, execution prices can exceed the apparent BUY protection, and broad SELL limits permit materially worse exits. The October reliability fixes remain useful; process health does not establish strategy fidelity or profitability.

## Evidence and scope

The review covers Git history, current source, all ten retained VPS application logs, the order and controls databases, the current health snapshot, service settings, recent service/health journal entries, and a complete public account review for October 22 at 6:37:11 PM Eastern through December 2 at 5:37:11 PM Eastern. Application logs span April 5 at 23:16:31 UTC through December 2 at 22:37:07 UTC and contain 2,451,092 unique timestamp/level/message events after deduplication. Multiline traceback continuations are outside that event count. Journal inspection supplements the application history; it is not a second full-history event census.

The private inputs and calculations are in gitignored `logs/review_2026-12-02/`: `application_logs.tar.gz`, `database_snapshot.json`, `performance_review.json`, `log_analysis.json`, `execution_analysis.json`, and `gaps_analysis.json`. Databases were queried in read-only transactions; snapshots were not restored into the bot. Public-account and local database reads are taken at slightly different times.

No live orders, restarts, deployments, configuration changes, manual pauses, or historical source replays were performed. The local `.env` was preserved. Raw logs, wallet records, and databases remain outside Git.

## Current service and execution evidence

| Observation | December 2 snapshot |
|---|---|
| Service | Active/running; zero systemd process restarts since October 23 at 04:45:28 UTC |
| Active source | `2a65e3e`, `/root/polymarket-deploy/releases/2a65e3e` |
| Local source reviewed | `677c838`; subsequent differences from deployed source concern defaults/docs/tests |
| Polling and order type | Five seconds after each completed cycle; FAK |
| Policy | Startup cleanup off; automatic external-sale pauses off; cash reserves zero |
| Journal | 1,197 filled orders, 24 currently rejected intents, no pending/unknown/submitting intents |
| Confirmed orders | 567 BUYs and 630 SELLs |
| Filled BUY notional | $3,299.94 before separately charged fees |
| Filled SELL proceeds | $1,465.62 before separately charged fees |
| Snapshot cash and NAV | About $39.71 cash and $1,347 total account value; marks fluctuate |
| Health | Fresh successful heartbeat, no reported issues; five-minute timer active |
| Alerts | No webhook configured; no `OnFailure` destination on bot or health unit |

No source ID was associated with multiple filled journal intents in the snapshot. This is useful evidence against duplicate copying of the same recorded signal; repeated purchases of the same asset can still arise from distinct source trades.

FAK generally filled close to the requested amount. Only four filled BUY orders filled less than half their requested cash budget; no filled SELL filled less than half its requested shares. A BUY median fill fraction of 1.0 and SELL median of approximately 0.998 do not include fees or imply portfolio alignment. Rejected intents can later grow into different source groups, so the 24 remaining rejected rows are not the complete history of failed attempts.

## Account performance differs materially from the target

Common public PnL snapshots span October 22 at 8:00 PM Eastern through December 2 at 4:58:49 PM Eastern.

| Change in cumulative USD metric | Target | Operator account |
|---|---:|---:|
| Economic PnL | +$58,348.87 | −$372.82 |
| Realized PnL | +$60,745.71 | −$196.16 |
| Unrealized PnL | −$9,954.74 | −$177.41 |
| Trade PnL | +$54,397.97 | −$362.57 |

These API metrics have their own definitions and should not be forced to add together. They are account-level dollar changes, not capital-normalized returns or exact bot-only attribution. The 41-day activity window reports one $0.01 deposit, 84 redemptions, and 41 yield events. Matching transaction hash, asset, and side links 1,197 of 1,233 public trade groups to journaled fills. The remaining 36 groups comprise six BUYs and 30 SELLs, about $558.06 total traded notional. They include activity outside journal coverage; they are not automatically classified as manual trades.

The target has 9,701 public transaction/asset/side groups in the window, versus 1,777 in a taker-only read. The old taker-only route would expose about 18.3% of those groups. This is feed visibility, not an 18.3% copying success rate. Current attribution links 2,125 target source groups to filled orders because one order may combine several source trades. Skipped sources cannot be treated as profitable missed opportunities without a separate counterfactual analysis.

## Matched historical win rates

The October 22–December 2 activity review identified 190 distinct outcome tokens with a journal-confirmed copied BUY. Public closed-position records were present on both wallets for 83 of these tokens at the December 2 follow-up. Requiring both wallets’ first entry and last position event to fall inside the original review window, a zero remaining balance, and a reported realized P&L leaves **31 matched tokens**. Count each token once. A win means positive API-reported realized P&L, and flat outcomes remain in the denominator. The wallet address filter excludes linked wallets. [Polymarket positions API](https://data-api.polymarket.com/v2/openapi.json)

| Outcome on the matched token | Count |
|---|---:|
| Both wallets profitable | 22 |
| Target profitable, operator lost | 2 |
| Operator profitable, target lost | 6 |
| Both wallets lost | 1 |

The target won 24/31 (77.4%) and the operator won 28/31 (90.3%). These are old-release, wallet-level results on selected closed positions. Different position sizes change the dollars won or lost. Excluding skipped entries, still-held tokens, pre-window holdings and unredeemed outcomes can materially change the win rate. Several outcomes can belong to one event. This sample cannot establish the new release’s effect or either wallet’s overall win rate.

Run `python scripts/review_matched_win_rate.py PATH_TO_PERFORMANCE_REVIEW_JSON` for a new public-market snapshot. Use `--closed-snapshot PATH` to reproduce an earlier sample with its private saved rows. Subsequent position activity can change what qualifies as closed. Use a review window starting at the release activation time for the post-release comparison. Report matched counts and signs, net dollars, target-entry coverage and still-open/skipped outcomes alongside any percentage.

## Minimum BUY sizing creates a structural mismatch

**Priority 1 — sizing policy.** Of 567 filled BUY orders, 497 (87.7%) requested exactly $5. The rule applies the minimum to each newly observed source group, while SELLs use proportional notional without that floor. Distinct tiny target BUYs can therefore accumulate a large operator holding, and proportional target SELLs need not unwind that accumulated excess.

Using each order's matched source trades and the nearest preceding logged portfolio snapshot within 120 seconds, the estimated proportional BUY budget totals about $1,280.77, versus $3,340.27 actually requested. The approximately $2,059.50 difference is an estimate of sizing amplification across requests, not a loss, final position excess, or guaranteed saving. Among $5 requests, the median requested amount is about 20 times that estimated proportional amount. Exact historical sizing inputs were not saved with each request.

One asset received 28 separate $5 BUY requests totaling about $140. The cap is 10% of NAV **per order**; it does not impose a cumulative asset or related-event exposure cap. Lowering a per-order cap alone would not fully address repeated small entries.

Evaluate accumulating small source trades into a bounded per-asset budget, or skipping subminimum entries, with SELL sizing linked to the copied position. Compare signal coverage and portfolio weights in a read-only replay before selecting a policy. Include an aggregate asset/event exposure limit in that evaluation. Changing the floor, batching, SELL sizing, or exposure limits requires operator approval before activation.

## Cash starvation continues after the execution fixes

**Priority 1 — allocation and entry selection.** The controls database records 2,376 distinct BUY source records deferred for insufficient spendable cash. There are 1,875 expired BUY deferrals; 1,863 also have an insufficient-cash record. These categories overlap and must not be added. Sources may subsequently encounter other guards or execute within their deadline.

Of 87,192 logged portfolio observations since the October 23 re-entry configuration change, 55,379 (63.5%) show cash below $5. The median observed cash is $3.78 and the minimum $0.03. These are event-weighted observations, not a time-weighted availability estimate. Frequent logging around busy periods affects the sample.

The cash guard is preventing unaffordable orders rather than curing an allocation problem. Minimum-size amplification is a plausible contributor, but the records do not isolate its full causal effect. A fixed reserve can also exclude trades and is not an established solution. Preserve zero reserve, five-minute deferral expiry, and no automatic purchase after funding until an alternative is evaluated and approved.

## The BUY midpoint guard does not cap the executable price

**Priority 1 — implementation and policy boundary.** `main.py::_pre_trade_allows` checks the midpoint against `MAX_PRICE_DEVIATION_VS_TARGET=0.08`. The later order limit is calculated separately, with retries adding up to five absolute price points. The executor enforces the overall 97¢ BUY cap, but does not clamp that order limit to reference price × 1.08.

Eighty filled BUY orders have average execution prices more than 8% above their stored reference. Examples include a 2¢ reference filled at 3¢, and a 1¢ reference filled at 1.4¢. An offline probe reproduces a midpoint that passes the 8% check while its submitted BUY limit exceeds that bound. This shows that the midpoint guard is not a hard execution-price guarantee. For grouped orders, the stored reference is the group's volume-weighted price and the limit can use the last source price, adding another difference between the checks.

Propose one explicitly approved maximum executable deviation, consistently applied to single and grouped BUYs after retry widening and tick rounding. Treat the configured limit as a hard bound in tests. This will intentionally reject some fills currently allowed; activate only after agreeing on that tradeoff.

## SELL execution prioritizes exiting over price protection

**Priority 1 — exit policy.** Effective `SELL_SLIPPAGE_FRACTION=0.99` and disabled SELL midpoint guards ordinarily produce a 1¢ minimum sale price. Observed examples include a 97.9¢ target reference with an 82¢ operator execution on December 2, and a grouped 53¢ reference with a 31¢ execution on October 26. The latter sold only 0.36 shares, so the largest price-point difference is not the largest dollar impact.

Across journal fills, the sum of executed shares × adverse difference from the stored reference is approximately $92.72 for BUYs and $38.67 for SELLs, or $131.39 combined before fees. Favorable differences offset adverse ones in these signed sums. This is a reference-price comparison at executed quantities, not recoverable loss or a full explanation of the account's −$372.82 PnL change. Latency, market movement, spreads, and source grouping all affect it.

Evaluate an exit-price bound with a defined escalation rule for deteriorating markets. A tighter bound can strand a losing position, so selecting it is a trading decision. Also fix the code inconsistency before enabling SELL guards: grouped SELLs bypass `_pre_trade_allows`, while single SELLs call it. An offline probe confirms the grouped path submits despite an enabled SELL guard that rejects the equivalent single trade. The current live SELL guard is disabled, so this inconsistency does not explain the present configuration's executions.

## Copying is substantially later than the poll interval

**Priority 2 — measure detection delay.** The median delay from the latest source timestamp to submission is 126 seconds for filled BUY orders and 131 seconds for filled SELL orders; the 90th percentiles are 271 and 243 seconds. Grouped orders can contain older constituents. The earliest recorded decision for matched filled source legs also has a median around 124–127 seconds.

These measurements include feed publication/indexing delay, time between polls, reads, earlier assets in the cycle, and any retries or deferrals. They do not identify a two-minute API delay or a two-minute internal queue by themselves. Record source time, first observation, per-request duration, submission time, and confirmation time separately. Benchmark a supported faster observation path in shadow mode before replacing the current feed; preserve durable identity and replay protection.

Since the October 23 policy change, logs contain 144 exhausted Data API reads and 26 collateral-read poll failures. The largest gap between logged portfolio snapshots is about 44.6 minutes during the October 28–29 outage; it is not a measured period of zero successful polls. All execution currently depends on the shared reads at the start of `run_once`, so unavailable BUY cash or target valuation can also delay SELL processing. The bounded 500-row feed has no durable historical catch-up cursor, making coverage during prolonged outages an unresolved concern.

## Mixed catch-up groups can discard exits of existing holdings

**Priority 2 — catch-up policy.** If unseen BUY and SELL source trades coexist for an asset, `run_once` marks the entire group processed without checking the operator's held shares. This avoids some stale entries but can discard exits of an existing position. The database contains 577 BUY and 352 SELL source records skipped as mixed catch-up; 189 of those SELL records concern assets with a prior journaled BUY. Prior ownership does not prove shares were still held at the skip time. An offline probe with explicit existing holdings confirms the SELL is discarded.

Define how chronological source trades should affect already-held copied shares, while continuing to avoid stale new entries. Replaying the existing skipped records into live orders would be unsafe and is not proposed. As of the public snapshot, 55 positive-value operator holdings have no matching positive-size ordinary target position, totaling about $291.81 in marks. That mismatch also includes legacy/manual positions and other skip causes; it is not attributable entirely to mixed catch-up behavior and does not establish that liquidation is beneficial.

## Monitoring and coverage improvements

**Priority 2 — actionable monitoring.** The five-minute health check reports heartbeat and uncertain-order problems, but the VPS has no configured webhook and neither service has an `OnFailure` handler. Local healthy snapshots therefore do not provide off-server notification. Add an operator-selected alert destination and an external heartbeat watcher. Do not send test messages or configure a destination without authorization. Include low-cash duration, oldest observed source age, fill-price deviation, and reason-specific skips in the health summary; keep operational availability distinct from copy quality.

**Priority 3 — accounting and audit completeness.** Store source timestamps, source notionals, actual sizing inputs, requested/final limits, and every terminal skip reason. Some grouped dust/zero-size branches currently mark sources processed without structured decisions. Keep public/manual activity separate from journal attribution, and add fees and redemption cash movements to performance accounting. Full dependency locking would make future test and server rebuilds more reproducible; only the execution SDK is exactly pinned today.

Combo execution remains unsupported and requires its own integration. Only one recent source record was explicitly skipped as requiring Combo RFQ. The 628 target Combo position rows in the current snapshot are all `RESOLVED_LOSS`, with no open Combo basis. Thus a large historical Combo error category is not proof that Combos explain the recent performance gap. Current official documentation describes the separate [Combo RFQ flow](https://docs.polymarket.com/trading/combos/overview). Ordinary [order limits](https://docs.polymarket.com/trading/place-orders) and [market-specific taker fees](https://docs.polymarket.com/trading/fees) should also inform the next execution/accounting design; present fee schedules cannot reconstruct all historical charges.

There are 288 positive-size redeemable positions, all marked at zero in this snapshot. Automatic redemption would not unlock positive marked cash from those particular rows. Existing redemption activity is not evidence that the bot itself implements automatic redemption.

## Historical fixes and validation

The earlier [April–October review](HISTORICAL_REVIEW.md) identified insufficient balance, old order-version failures, invalid ticks, FOK liquidity failures, and incompatible Combo routing. The retained application-log rescan reproduces 21,446 historical `market not found` retry lines, 7,629 invalid-tick retries, 2,583 order-version retries, 150 explicit allowance retries, and 13,666 FOK-liquidity retries. It also finds 21,229 insufficient-balance retries over the longer archive, versus 21,226 at the earlier review cutoff. These are repeated attempts, not independent source trades.

Since the October 23 policy change, the observed order rejections are FAK zero-match errors; the old tick/version/market-metadata retry patterns do not recur in that window. There are 475 application rejection messages and nine give-up messages, with occasional smaller fallback attempts. SDK and application errors describe overlapping events and are not summed. Cash deferrals now replace historical unaffordable BUY submission loops.

All 106 repository tests pass in a new Python 3.13 environment with the pinned execution SDK; dependency consistency passes. Three temporary offline probes separately reproduced mixed-group exit suppression, grouped SELL guard bypass, and a BUY limit exceeding the midpoint deviation bound. Those probes placed no exchange orders and were removed after the review. The old temporary test environment no longer contained the execution SDK; the checkout's original `.venv` was preserved.

The next proposed implementation should combine consistent executable-price bounds, complete timing/sizing telemetry, and grouped-SELL guard consistency. Compare alternative minimum-size and exit policies in a read-only replay, then obtain approval for the concrete live trading-policy changes. Preserve fresh target BUY re-entry after manual sales, current processed IDs, both SQLite databases, zero reserve, and disabled bulk startup cleanup throughout that work.
