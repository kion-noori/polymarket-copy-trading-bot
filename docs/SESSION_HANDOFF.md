# Session handoff — December 2, 2026

This is the starting point for a future conversation. It summarizes recorded work, rather than asserting that the server is still in the same state. Inspect Git and read current VPS status before making operational changes. Times below use America/New_York unless marked UTC.

## Active release and follow-up

Release `60a88cb` activated with operator approval at 6:20:54 PM Eastern on December 2. The dedicated interpreter, source/price limits, cash policy and fresh BUY re-entry preference were verified. Both bot and health service load [the live profile](../deploy/copy-fidelity.env). The first new poll succeeded, health was clean and the timer active at 6:21 PM. At 6:26:45 PM Eastern the bot and health timer were active, with zero new target sources or orders since activation. All 118 tests passed locally and on the VPS. The [deployment notes](DEPLOYMENT_NOTES.md) record the consistent state backup, server release and recovery bundle.

Next review the first natural BUY and SELL and then a representative window of fills and skips. Inspect frozen source budgets, exact signed prices, source-to-feed and feed-to-submission delays, unfilled protected exits, cash and position weights. External alert delivery still needs a private destination. The historical replay of previously filled BUY groups produced 156 eligible requests totaling $1,130.70 at the approved $2 threshold, versus 567 historical requests totaling $3,340.27. That comparison measures requested budgets only.

The follow-up [matched win-rate comparison](TRADING_REVIEW_2026-12-02.md#matched-historical-win-rates) found 28/31 profitable operator positions and 24/31 profitable target positions under the previous release on the same selected closed tokens. The read-only reporting script is a GitHub update and requires no trading service restart.

## Pre-deployment review

A read-only [history and improvement review](TRADING_REVIEW_2026-12-02.md) was completed December 2, with VPS observations around 5:35–5:43 PM Eastern. All ten retained application logs were scanned (2,451,092 unique structured events, April–December), alongside current journal/controls snapshots, service settings and a 41-day public account report. No live policy, code, service or state was changed.

The service still runs `2a65e3e` from the recorded release directory, with zero process restarts since October 23. Health was fresh and clean, the timer active, and the journal contained 1,197 filled orders (567 BUYs, 630 SELLs), 24 rejected intents and no pending/unknown/submitting intents. No filled source identity was duplicated across filled intents. These are December 2 snapshots, not ongoing health guarantees.

Main findings: 497 of 567 BUYs requested exactly $5; 1,875 BUY deferrals expired; 80 filled BUYs exceeded the stored reference by more than 8% because the midpoint guard does not bound the executable limit. SELLs ordinarily permit 1¢ exits. Median source-to-submission delays were about 126–131 seconds. Mixed catch-up groups discard SELLs even when holdings exist; grouped SELLs also bypass an enabled SELL guard. The current live SELL guard is disabled. Alerts have no webhook or systemd failure destination.

Common October 22–December 2 public PnL snapshots show account economic PnL down $372.82 versus target up $58,348.87. These are dollar metric changes, not comparable ROI or exact bot-only attribution. The full review documents manual/legacy activity, grouped sources, fees, sizing estimates and scope limits. All 106 repository tests and dependency consistency passed in `/tmp/polymarket-audit-py313-20261202`; three offline probes confirmed the code-path findings. Private raw data/calculations remain gitignored under `logs/review_2026-12-02/`.

The subsequent deployment addressed signed prices, grouping, timing, small-entry sizing and exits. Aggregate exposure limits remain a separate policy decision.

## Operator preferences and decisions

- The goal is better copying fidelity and evidence about the performance gap versus the target trader. Increased returns have not been established by these changes.
- Save completed code and documentation to GitHub. The operator prefers the agent to manage code and VPS deployments without requiring manual coding.
- Agent-managed SSH deployment is authorized within the agreed scope. Confirm proposed new trading policies before activation unless already explicitly authorized.
- Manual profit-taking must allow a later fresh eligible target BUY of the same asset. Automatic external-sale pauses were explicitly disabled; retain this preference on deployment and rollback. Explicit operator-requested CLI pauses remain available.
- Keep no fixed cash reserve, account for pending BUY budgets, and expire cash/quote/pending/activity BUY deferrals after five minutes. Preserve existing sizing and price limits.
- Bulk startup cleanup and live Combo execution remain disabled. Funding the account or a lower market price alone does not trigger catch-up purchases.

## October implementation and deployment history

API v2 migration, maker/taker coverage, SELL share sizing, quotes/ticks, FAK partials, persistent order recovery, cash controls, structured Combo skips, a holdings review and five-minute local health checks are implemented. The forensic review found actual historical insufficient BUY balance and several independent execution problems. Manual sales plausibly explain some no-share SELL skips; the evidence does not establish a precise bot-only ROI or one cause for the entire performance gap.

The manual-sale policy update was saved and pushed in `05367b4` (`Allow fresh target buys after manual exits`). It changes future source defaults/examples and adds a regression. The VPS uses the existing release's supported configuration flag; its trading source was not replaced. Later documentation commits are available in `git log`.

The following table records the October verification; the December snapshot above rechecked the active release and service.

| Item | October verified value |
|---|---|
| SSH | `root@216.238.91.62`, key authentication working |
| Bot service | `polymarket-bot`, systemd |
| Live source | `2a65e3e5630b2807b309ff34603d9eaaf6fe62b2` |
| Working directory | `/root/polymarket-deploy/releases/2a65e3e` |
| Interpreter | Active release's `.venv/bin/python` |
| Configuration change | October 23, 12:45 AM Eastern; `2026-10-23T04:45:28Z` |
| Poll / order / cleanup | `POLL_INTERVAL_SEC=5`, `COPY_ORDER_TYPE=FAK`, `RECONCILE_ON_START=0` |
| Cash policy | Both reserve settings `0`; `CASH_DEFERRAL_SEC=300` |
| Manual-sale policy | `MANUAL_EXIT_PROTECTION=0` in systemd and shared `.env` |
| Health timer | `polymarket-bot-health.timer`, every five minutes |
| Validation | 106 local tests; deployed source passed 105 local/VPS tests at activation |

After the configuration change, a fresh successful poll, active service/timer, zero restarts and no health issues were verified. No existing automatic pauses needed clearing. Later journal inspection verified three filled BUYs and one rejected BUY attempt since the controls release's original activation at `2026-10-23T02:38:28Z`. These observations are not a claim about future health, returns or re-entry after a particular manual sale. No test trade was forced.

The release symlinks `.env`, `state/` and `logs/` to `/root/polymarket-copy-trading-bot`. The original checkout remains at older source and is not the active code path. A pull there will not deploy the bot. Systemd overrides take precedence over `.env`; the separate health process reads the shared `.env` and needs matching policy settings.

## Recovery and private records

- Current recovery bundle: `/root/polymarket-deploy/checkpoints/copy-fidelity-validated-60a88cb`.
- Consistent private backup before the December activation: `/root/polymarket-deploy/checkpoints/before-copy-fidelity-20261202T232053Z`.
- Deployment manifest: `/root/polymarket-deploy/deployment.json`.
- Health snapshot: `/root/polymarket-copy-trading-bot/logs/health_latest.json`.
- Preserve the latest `state/seen_trades.json`, `state/orders.sqlite3` and `state/controls.sqlite3`. Restoring an old state snapshot after live trading can replay purchases.

The October recovery bundle without `-no-external-pauses` would re-enable the previous automatic-pause policy. Use the current [recovery procedure](CHECKPOINTS.md). Raw reports, credentials and state stay private and out of Git.

## Resume procedure and next work

1. Read `git status --short` and recent commits. Read [project status](PROJECT_STATUS.md), [deployment notes](DEPLOYMENT_NOTES.md) and [ops commands](OPS_NOTES.md) for the relevant task.
2. For server work, inspect current service working directory/interpreter, effective nonsecret settings, recent logs, health snapshot and pending/unknown orders without restarting first. Do not treat this document's snapshots as live readings.
3. For code changes, use a compatible local environment. The Mac's existing `.venv` has an incompatible CPU build; the December review used `/tmp/polymarket-audit-py313-20261202/bin/python` with 106 passing tests. The same interpreter passed all 118 deployment tests. The old `/tmp/polymarket-review-venv/bin/python` no longer had the execution SDK. If needed, create a Python 3.13 environment from `requirements-dev.txt`.
4. The October iteration checklist is complete. The December review now supplies the confirmed-fill and reason-specific evaluation; start with its prioritized findings before proposing the next trading change.
5. Dedicated Combo execution, target-cash-aware sizing, automatic redemption, bulk cleanup and automatic portfolio top-ups are unresolved capabilities or separate policy choices. This list does not authorize activation.

The [API reference](POLYMARKET_API_REFERENCE.md) records official documentation checked October 22, including the announced October 24 Data API v1 retirement. Recheck official documentation when changing integrations. Avoid confusing historical retry counts, feed visibility or retained Combo holdings with missed-profit estimates.

## Document map

- [README](../README.md): product behavior, setup and settings.
- [Project status](PROJECT_STATUS.md): implemented work, current deployment and historical validation.
- [Copy controls](COPY_CONTROLS.md): cash, re-entry, optional attribution and Combo limitations.
- [Iteration checklist](ITERATION_CHECKLIST.md): completed release scope and validation.
- [Deployment notes](DEPLOYMENT_NOTES.md), [ops commands](OPS_NOTES.md), [checkpoints](CHECKPOINTS.md): live operations and recovery.
- [Design notes](DESIGN_NOTES.md), [API reference](POLYMARKET_API_REFERENCE.md): implementation and integration context.
- [Historical review](HISTORICAL_REVIEW.md): retained log evidence and limits of causal attribution.
- [December review](TRADING_REVIEW_2026-12-02.md): current fill/skip measurements, performance comparison and prioritized changes.
