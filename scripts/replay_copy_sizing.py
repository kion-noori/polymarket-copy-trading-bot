"""Compare BUY budgets and price bounds on the private December audit snapshots."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path


def compare(directory):
    def read(name):
        return json.loads((directory / name).read_text())

    target = read('performance_review.json')['raw_target_trades']
    trades = {f"{t['transactionHash']}:{t['asset']}:{t['side']}": t for t in target}
    marks = read('log_analysis.json')['portfolios']
    times = [datetime.fromisoformat(r['at']).replace(tzinfo=timezone.utc).timestamp() for r in marks]
    orders = read('database_snapshot.json')['orders']['orders']
    groups = []
    outside = defaultdict(int)
    original = 0
    for order in sorted(orders, key=lambda r: r['submitted_at']):
        if order['status'] != 'filled':
            continue
        request = json.loads(order['request'])
        fills = json.loads(order['fills'])
        price = sum(r['notional_usd'] for r in fills) / sum(r['shares'] for r in fills)
        side = request['side']
        ratio = price / request['reference_price']
        if (side == 'BUY' and ratio > 1.08 + 1e-8) or (side == 'SELL' and ratio < .92 - 1e-8):
            outside[side] += 1
        at = order['submitted_at']
        if side == 'SELL':
            groups.append((at, order['asset'], side, 0, 0))
            continue
        i = bisect_right(times, at) - 1
        if i < 0 or at - times[i] > 120 or not all(k in trades for k in request['source_ids']):
            continue
        value = sum(trades[k]['price'] * trades[k]['size'] for k in request['source_ids'])
        budget = value * marks[i]['nav'] / marks[i]['target_positions']
        groups.append((at, order['asset'], side, budget, .10 * marks[i]['nav']))
        original += request['notional_usd']

    def replay(minimum, accumulate):
        pending = defaultdict(list)
        submitted = 0
        requested = 0
        for at, asset, side, budget, cap in groups:
            if side == 'SELL':
                pending.pop(asset, None)
                continue
            basket = [(when, usd) for when, usd in pending[asset] if when + 300 > at]
            basket.append((at, budget))
            amount = min(sum(usd for _, usd in basket), cap)
            if amount >= minimum:
                submitted += 1
                requested += amount
                pending.pop(asset, None)
            elif accumulate:
                pending[asset] = basket
        return {'requests': submitted, 'budget_usd': round(requested, 2)}

    return {'matched_historical_buys': sum(row[2] == 'BUY' for row in groups),
            'historical_requested_usd': round(original, 2),
            'skip_below_5': replay(5, False), 'accumulate_to_5': replay(5, True),
            'accumulate_to_2': replay(2, True), 'average_fill_outside_8_percent': dict(outside),
            'scope': 'Previously filled groups only, historical intent times and nearby NAV marks. '
                     'A filled SELL clears the simulated basket. No order book, alternative fills, '
                     'cash recycling, fees or hypothetical returns are simulated.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    print(json.dumps(compare(parser.parse_args().directory), indent=2))
