"""Frozen starter-battle move-selection protocol, shared by all policies."""

import json
import random
import time
from collections import Counter, deque

PROTOCOL = "starter-moves-v1"
# Gen I move facts: https://github.com/pret/pokered/blob/master/data/moves/moves.asm
# All four moves are Normal; damage is neutral against all three starter species.
# Accuracy is the nominal game value, not an exact damage or hit-chance simulator.
MOVE_INFO = {
    "TACKLE": {"power": 35, "accuracy": 95, "effect": "damage"},
    "SCRATCH": {"power": 40, "accuracy": 100, "effect": "damage"},
    "GROWL": {"power": 0, "accuracy": 100, "effect": "lower opponent Attack one stage"},
    "TAIL_WHIP": {"power": 0, "accuracy": 100, "effect": "lower opponent Defense one stage"},
}
PROMPT = """Win this Pokemon Red (Generation I) starter-versus-rival battle.
Choose one of legal_actions as JSON, with no prose. Prefer winning, then fewer
turns and more remaining HP. You control move selection only: no items, switching,
running, navigation or finish action. Mandatory text advances automatically.
The same observations and move_reference are available to every policy. All
damaging moves in this experiment are Normal and neutral against these starters.
Use current HP, PP, move effects and recent outcomes to choose your next move.
"""


def legal_moves(observation):
    if observation["decision"] != "battle" or "fight" not in observation["actions"]:
        raise ValueError("Expected an actionable battle menu")
    moves = observation["battle"]["player"]["moves"]
    if any(move["name"] not in MOVE_INFO for move in moves):
        raise ValueError("This protocol supports starter moves only")
    options = [{"action": "fight", "move_index": m["index"]} for m in moves if m["pp"] > 0]
    if not options:
        raise ValueError("No usable moves; Struggle is outside this protocol")
    return options


def action_schema(options):
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["fight"]},
            "move_index": {"type": "integer", "enum": [o["move_index"] for o in options]},
        },
        "required": ["action", "move_index"],
        "additionalProperties": False,
    }


def valid_action(action, options):
    return (
        isinstance(action, dict)
        and set(action) == {"action", "move_index"}
        and type(action["move_index"]) is int
        and action in options
    )


class GreedyPolicy:
    """Highest nominal power x accuracy among usable moves; low-index tie break."""

    def choose(self, payload):
        moves = {m["index"]: m for m in payload["battle"]["player"]["moves"]}
        reference = payload["move_reference"]
        return max(
            payload["legal_actions"],
            key=lambda a: (
                reference[moves[a["move_index"]]["name"]]["power"]
                * reference[moves[a["move_index"]]["name"]]["accuracy"],
                -a["move_index"],
            ),
        )


class RandomPolicy:
    def __init__(self, seed):
        self.random = random.Random(seed)

    def choose(self, payload):
        return self.random.choice(payload["legal_actions"])


class CallBudgetReached(Exception):
    pass


class ModelPolicy:
    def __init__(
        self,
        client,
        record_request,
        record_response,
        *,
        prompt=PROMPT,
        schema_builder=action_schema,
    ):
        self.client = client
        self.record_request, self.record_response = record_request, record_response
        self.calls = self.prompt_tokens = self.output_tokens = 0
        self.seconds = 0.0
        self.prompt, self.schema_builder = prompt, schema_builder

    def choose(self, payload):
        schema = self.schema_builder(payload["legal_actions"])
        messages = [
            {"role": "system", "content": self.prompt},
            {"role": "user", "content": json.dumps(payload)},
        ]
        self.record_request(messages, schema)  # Durable budget debit BEFORE network call.
        self.calls += 1
        started = time.monotonic()
        try:
            response = self.client.request(messages, schema)
        finally:
            self.seconds += time.monotonic() - started
        self.record_response(response)
        self.prompt_tokens += response.get("prompt_eval_count", 0)
        self.output_tokens += response.get("eval_count", 0)
        return json.loads(response["message"]["content"])


def run_episode(
    agent,
    monitor,
    policy,
    record,
    *,
    max_decisions=20,
    max_actions=80,
    prepare_payload=None,
    validate_action=valid_action,
):
    """All policies share observations, automatic text, validation and budgets.

    monitor.outcome is a frame-observed terminal HP condition, not a model claim.
    The supplied monitor defines the terminal condition for its fixture family.
    """
    history = deque(maxlen=6)
    decisions = advances = 0
    stop = "action_limit"
    initial = agent.observe()
    last = initial
    for _ in range(max_actions):
        if monitor.outcome:
            stop = monitor.outcome
            break
        if monitor.exhausted:
            stop = "frame_limit"
            break
        observation = agent.observe()
        last = observation
        if not observation["battle"]["active"]:
            stop = "unverified_end"
            break
        if observation["actions"] == ["advance"]:
            action = {"action": "advance"}
            advances += 1
        else:
            if decisions >= max_decisions:
                stop = "decision_limit"
                break
            try:
                if prepare_payload:
                    payload = prepare_payload(observation, list(history))
                    options = payload["legal_actions"]
                else:
                    options = legal_moves(observation)
                    payload = {
                        "battle": observation["battle"],
                        "move_reference": MOVE_INFO,
                        "legal_actions": options,
                        "recent_outcomes": list(history),
                    }
            except ValueError:
                stop = "unsupported_state"
                break
            decisions += 1
            try:
                action = policy.choose(payload)
            except CallBudgetReached:
                decisions -= 1
                stop = "call_budget"
                break
            except OSError as error:
                record({"event": "api_error", "detail": str(error)})
                stop = "api_error"
                break
            except (ValueError, KeyError, TypeError):
                stop = "invalid_response"
                break
            if not validate_action(action, options):
                stop = "invalid_action"
                break
        result = agent.execute(action)
        last = result["observation"]
        record({"event": "action", "request": action, "result": result})
        history.append({"action": action, "status": result["status"], "battle": last["battle"]})
        if monitor.outcome:
            stop = monitor.outcome
            break
        if monitor.exhausted:
            stop = "frame_limit"
            break
        if result["status"] not in ("completed", "submitted"):
            stop = "controller_error"
            break
    return {
        "outcome": stop,
        "decisions": decisions,
        "automatic_advances": advances,
        "frames": monitor.frames,
        "initial_battle": initial["battle"],
        "final_battle": monitor.terminal or last["battle"],
        "initial_party": initial.get("party", []),
        "final_party": last.get("party", []),
        "initial_inventory": initial.get("inventory", []),
        "final_inventory": last.get("inventory", []),
        "model_calls": getattr(policy, "calls", 0),
        "prompt_tokens": getattr(policy, "prompt_tokens", 0),
        "output_tokens": getattr(policy, "output_tokens", 0),
        "inference_seconds": getattr(policy, "seconds", 0.0),
    }


def summarize(results):
    summary = {}
    for policy in sorted({row["policy"] for row in results}):
        rows = [r for r in results if r["policy"] == policy]
        counts = Counter(r["outcome"] for r in rows)
        resolved = counts["win"] + counts["loss"] + counts["draw"]
        wins = [r for r in rows if r["outcome"] == "win"]
        summary[policy] = {
            "episodes": len(rows),
            "outcomes": dict(counts),
            "resolved_battles": resolved,
            "win_rate_all_attempts": counts["win"] / len(rows),
            "win_rate_resolved": counts["win"] / resolved if resolved else None,
            "mean_decisions_on_wins": sum(r["decisions"] for r in wins) / len(wins)
            if wins
            else None,
            "model_calls": sum(r["model_calls"] for r in rows),
            "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
            "output_tokens": sum(r["output_tokens"] for r in rows),
        }
    return summary
