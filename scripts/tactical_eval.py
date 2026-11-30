"""Register local wild-battle saves and compare fight/switch/heal policies."""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyboy import PyBoy

from autonomous_controller.agent_interface import AgentInterface
from autonomous_controller.game_data import validate_rom
from autonomous_controller.gemini_client import DEFAULT_MODEL, GeminiClient
from evaluation.battle import CallBudgetReached, ModelPolicy, RandomPolicy, run_episode, summarize
from evaluation.tactical import (
    PROMPT,
    PROTOCOL,
    TacticalPolicy,
    legal_actions,
    payload,
    schema,
    valid_action,
)
from memory_state.game_state import PokemonGameState
from scripts.battle_eval import BattleMonitor, digest, positive, write_json


class WildBattleMonitor(BattleMonitor):
    """Record enemy faint or entire party loss; an active faint alone is not loss."""

    def tick(self, count=1, *args, **kwargs):
        # Parent's single-combatant faint oracle must remain disabled.
        armed, self.armed = self.armed, False
        try:
            for _ in range(count):
                super().tick(1, *args, **kwargs)
                if not armed or self.outcome or self.memory[0xD057] != 1:
                    continue
                enemy_hp = self.memory[0xCFE6] * 256 + self.memory[0xCFE7]
                party_hp = [
                    self.memory[0xD16C + 44 * i] * 256 + self.memory[0xD16D + 44 * i]
                    for i in range(self.memory[0xD163])
                ]
                if enemy_hp == 0 or not any(party_hp):
                    self.outcome = (
                        "draw"
                        if enemy_hp == 0 and not any(party_hp)
                        else ("win" if enemy_hp == 0 else "loss")
                    )
                    self.terminal = {"party_hp": party_hp, "opponent_hp": enemy_hp}
        finally:
            self.armed = armed
        return True


def validate_start(observation):
    if not observation["battle"]["active"] or observation["battle"]["kind"] != "wild":
        raise ValueError("This protocol supports active wild battles only")
    if observation["decision"] not in ("battle", "switch"):
        raise ValueError("Checkpoint must be at a battle or forced-switch decision")
    if not any(m["hp"] > 0 for m in observation["party"]):
        raise ValueError("No surviving party member")
    legal_actions(observation)


def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    if len({p.stem for p in args.states}) != len(args.states):
        raise ValueError("State filenames must have unique stems")
    cases = [{"id": p.stem, "sha256": digest(p), "path": str(p.resolve())} for p in args.states]
    config = {
        "protocol": PROTOCOL,
        "model": args.model,
        "cases": cases,
        "provenance": args.provenance,
        "max_calls": args.max_calls,
        "max_decisions": 30,
        "max_actions": 120,
        "frame_limit": 60000,
        "seed": args.seed,
        "prompt": PROMPT,
        "rom_sha256": digest(args.rom),
        "code_sha256": {
            p: digest(ROOT / p)
            for p in (
                "evaluation/battle.py",
                "evaluation/tactical.py",
                "scripts/tactical_eval.py",
                "scripts/battle_eval.py",
                "autonomous_controller/agent_interface.py",
                "autonomous_controller/battle_controller.py",
                "autonomous_controller/gemini_client.py",
                "memory_state/battle_data.py",
                "game_data/battle.json",
            )
        },
    }
    config_path = args.output / "config.json"
    if config_path.exists() and json.loads(config_path.read_text()) != config:
        raise ValueError("Configuration changed; use another output directory")
    write_json(config_path, config)
    results_path, ledger = args.output / "results.jsonl", args.output / "requests.jsonl"
    results = (
        [json.loads(line) for line in results_path.read_text().splitlines()]
        if results_path.exists()
        else []
    )
    used = len(ledger.read_text().splitlines()) if ledger.exists() else 0
    client = GeminiClient(args.model, timeout=45) if "gemini" in args.policies else None
    game = PyBoy(str(args.rom), window="null", sound_emulated=False)
    try:
        game.set_emulation_speed(0)
        for case in cases:
            for policy_name in args.policies:
                if any(r["case"] == case["id"] and r["policy"] == policy_name for r in results):
                    continue
                if policy_name == "gemini" and used >= args.max_calls:
                    return
                trace_path = args.output / f"{case['id']}-{policy_name}.jsonl"
                with open(case["path"], "rb") as f:
                    game.load_state(f)
                monitor = WildBattleMonitor(game)
                agent = AgentInterface(monitor, PokemonGameState(monitor))
                initial = agent.observe()
                validate_start(initial)
                monitor.armed = True
                with trace_path.open("x", encoding="utf-8") as trace:

                    def record(event):
                        trace.write(json.dumps(event) + "\n")
                        trace.flush()

                    def request(messages, response_schema):
                        nonlocal used
                        if used >= args.max_calls:
                            raise CallBudgetReached()
                        with ledger.open("a", encoding="utf-8") as f:
                            f.write(
                                json.dumps(
                                    {
                                        "case": case["id"],
                                        "call": used + 1,
                                        "utc": datetime.now(timezone.utc).isoformat(),
                                    }
                                )
                                + "\n"
                            )
                            f.flush()
                        used += 1
                        record(
                            {"event": "request", "messages": messages, "schema": response_schema}
                        )

                    policy = {
                        "scripted": lambda: TacticalPolicy(),
                        "random": lambda: RandomPolicy(args.seed + int(case["sha256"][:8], 16)),
                        "gemini": lambda: ModelPolicy(
                            client,
                            request,
                            lambda r: record({"event": "response", "response": r}),
                            prompt=PROMPT,
                            schema_builder=schema,
                        ),
                    }[policy_name]()
                    record(
                        {
                            "event": "start",
                            "case": case["id"],
                            "policy": policy_name,
                            "observation": initial,
                        }
                    )
                    result = run_episode(
                        agent,
                        monitor,
                        policy,
                        record,
                        max_decisions=30,
                        max_actions=120,
                        prepare_payload=payload,
                        validate_action=valid_action,
                    )
                    result.update(case=case["id"], policy=policy_name)
                    result["new_faints"] = sum(m["hp"] == 0 for m in result["final_party"]) - sum(
                        m["hp"] == 0 for m in result["initial_party"]
                    )
                    result["items_spent"] = sum(
                        i["quantity"] for i in result["initial_inventory"]
                    ) - sum(i["quantity"] for i in result["final_inventory"])
                    record({"event": "result", **result})
                results.append(result)
                with results_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(result) + "\n")
                write_json(args.output / "summary.json", summarize(results))
                print(
                    case["id"],
                    policy_name,
                    result["outcome"],
                    f"decisions={result['decisions']} items={result['items_spent']} faints={result['new_faints']}",
                    flush=True,
                )
                if result["outcome"] in ("api_error", "call_budget"):
                    return
    finally:
        game.stop(save=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--states", type=Path, nargs="+", required=True)
    parser.add_argument("--rom", type=Path, default=ROOT / "Pokemon_Red/Red.gb")
    parser.add_argument("--output", type=Path, default=ROOT / "status/tactical-eval")
    parser.add_argument(
        "--provenance", choices=("unverified", "natural", "synthetic"), default="unverified"
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-calls", type=positive, default=60)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument(
        "--policies",
        nargs="+",
        choices=("scripted", "random", "gemini"),
        default=["scripted", "random"],
    )
    args = parser.parse_args()
    validate_rom(args.rom)
    run(args)


if __name__ == "__main__":
    main()
