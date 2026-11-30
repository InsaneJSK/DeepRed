"""Evaluation fairness, bounded execution, and outcome-accounting contracts."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from evaluation.battle import (
    MOVE_INFO,
    CallBudgetReached,
    GreedyPolicy,
    ModelPolicy,
    RandomPolicy,
    legal_moves,
    run_episode,
    summarize,
    valid_action,
)


def observation():
    return {
        "decision": "battle",
        "actions": ["fight"],
        "battle": {
            "active": True,
            "player": {
                "moves": [
                    {"name": "GROWL", "index": 0, "pp": 40},
                    {"name": "SCRATCH", "index": 1, "pp": 35},
                ]
            },
        },
    }


def test_policy_choices_and_constraints(subtests):
    obs = observation()
    payload = {
        "battle": obs["battle"],
        "move_reference": MOVE_INFO,
        "legal_actions": legal_moves(obs),
    }
    assert GreedyPolicy().choose(payload) == {"action": "fight", "move_index": 1}
    # A reasonable heuristic follows usable move characteristics, not slot zero.
    obs["battle"]["player"]["moves"][1]["pp"] = 0
    payload["legal_actions"] = legal_moves(obs)
    assert GreedyPolicy().choose(payload)["move_index"] == 0
    obs["battle"]["player"]["moves"][0]["name"] = "UNKNOWN"
    with pytest.raises(ValueError, match="starter moves"):
        legal_moves(obs)
    options = legal_moves(observation())
    payload["legal_actions"] = options
    a, b = RandomPolicy(42), RandomPolicy(42)
    assert [a.choose(payload) for _ in range(20)] == [b.choose(payload) for _ in range(20)]
    for action in (
        {"action": "run"},
        {"action": "fight", "move_index": True},
        {"action": "fight", "move_index": 2},
        {"action": "fight", "move_index": 0, "extra": 1},
    ):
        with subtests.test(action=action):
            assert not valid_action(action, options)


def test_episode_outcomes_and_budgets(subtests):
    for scenario in ("win", "loss", "api_error", "invalid_action", "decision_limit", "call_budget"):
        with subtests.test(scenario=scenario):
            monitor = SimpleNamespace(outcome=None, exhausted=False, terminal=None, frames=0)
            agent = Mock()
            agent.observe.side_effect = lambda: deepcopy(observation())
            policy = Mock(spec=["choose"])
            policy.choose.return_value = {"action": "fight", "move_index": 1}
            if scenario == "api_error":
                policy.choose.side_effect = OSError("Quota")
            if scenario == "call_budget":
                policy.choose.side_effect = CallBudgetReached()
            if scenario == "invalid_action":
                policy.choose.return_value = {"action": "run"}

            def execute(action):
                assert action["action"] == "fight"
                if scenario in ("win", "loss"):
                    monitor.outcome = scenario
                return {"status": "submitted", "observation": observation()}

            agent.execute.side_effect = execute
            result = run_episode(agent, monitor, policy, lambda e: None, max_decisions=2)
            assert result["outcome"] == scenario
            assert agent.execute.call_count == (
                2 if scenario == "decision_limit" else 1 if scenario in ("win", "loss") else 0
            )
    # Ending battle alone is insufficient evidence of a win.
    obs = observation()
    obs["battle"]["active"] = False
    agent.observe.side_effect = lambda: deepcopy(obs)
    monitor.outcome = None
    assert run_episode(agent, monitor, policy, lambda e: None)["outcome"] == "unverified_end"


def test_model_budget_and_summary_denominators():
    client, debit = Mock(), Mock(side_effect=CallBudgetReached())
    policy = ModelPolicy(client, debit, lambda response: None)
    with pytest.raises(CallBudgetReached):
        policy.choose({"legal_actions": [{"action": "fight", "move_index": 0}]})
    client.request.assert_not_called()
    assert policy.calls == 0
    base = {
        "policy": "gemini",
        "decisions": 4,
        "model_calls": 4,
        "prompt_tokens": 100,
        "output_tokens": 10,
    }
    result = summarize(
        [{**base, "outcome": outcome} for outcome in ("win", "loss", "api_error", "decision_limit")]
    )["gemini"]
    assert result["win_rate_all_attempts"] == 0.25
    assert result["win_rate_resolved"] == 0.5
    assert result["outcomes"]["api_error"] == 1
    assert result["mean_decisions_on_wins"] == 4

    # The loss oracle must retain fainting even if Oak's script heals immediately.
    from scripts.battle_eval import BattleMonitor

    game = Mock(memory=bytearray(65536))
    game.memory[0xD057] = 2
    game.memory[0xD016] = game.memory[0xCFE7] = 20
    monitor = BattleMonitor(game, limit=3)
    monitor.armed = True
    monitor.tick()
    assert monitor.outcome is None
    game.memory[0xD016] = 0
    monitor.tick()
    assert monitor.outcome == "loss"
    game.memory[0xD016] = 20  # Post-battle healing must not turn a loss into a win.
    game.memory[0xCFE7] = 0
    monitor.tick()
    assert monitor.outcome == "loss" and monitor.terminal["player_hp"] == 0
    with pytest.raises(TimeoutError):
        monitor.tick()
    assert monitor.exhausted
