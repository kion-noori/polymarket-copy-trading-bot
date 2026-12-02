from scripts.review_matched_win_rate import compare


def test_only_scores_wallet_matched_fully_closed_pairs_with_observed_cost_basis():
    def position(token, wallet, pnl, **overrides):
        return dict(token_id=token, proxy_wallet=wallet, status="CLOSED", current_size=0,
                    first_entry_at=10, last_event_at=20, realized_pnl=pnl) | overrides

    target = [position(t, "T", 2) for t in ("paired", "flat", "legacy", "late", "unclosed", "missing")]
    mine = [position("paired", "M", -1), position("paired", "linked", 3), position("flat", "M", 0),
            position("legacy", "M", 1, first_entry_at=9), position("late", "M", 1, last_event_at=21),
            position("unclosed", "M", 1, status="OPEN"), position("missing", "M", None)]
    report = compare({"start": 10, "end": 20}, {row["token_id"] for row in target},
                     {"target": target, "mine": mine}, {"target": "t", "mine": "m"})
    assert report["closed_on_both_wallets"] == 5
    assert report["eligible_pairs"] == report["target_wins"] == 2
    assert report["operator_wins"] == 0
    assert report["outcome_pairs"] == {"target_win_operator_loss": 1, "target_win_operator_flat": 1}
