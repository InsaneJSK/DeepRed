"""Prepare natural starter-battle fixtures and compare move-selection policies."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyboy import PyBoy

from autonomous_controller.agent_interface import AgentInterface
from autonomous_controller.controller import AutonomousController
from autonomous_controller.emulator_session import EmulatorSession
from autonomous_controller.game_data import validate_rom
from autonomous_controller.gemini_client import DEFAULT_MODEL, GeminiClient
from autonomous_controller.interrupt_handler import BattleInterrupt
from evaluation.battle import (
    PROMPT,
    PROTOCOL,
    CallBudgetReached,
    GreedyPolicy,
    ModelPolicy,
    RandomPolicy,
    legal_moves,
    run_episode,
    summarize,
)
from memory_state.game_state import PokemonGameState


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


class BattleMonitor(EmulatorSession):
    def __init__(self, game, limit=60000):
        super().__init__(game)
        self.limit, self.frames = limit, 0
        self.outcome = self.terminal = None
        self.armed = self.exhausted = False

    def tick(self, count=1, *args, **kwargs):
        for _ in range(count):
            if self.frames >= self.limit:
                self.exhausted = True
                raise TimeoutError("Episode frame limit")
            super().tick(1, *args, **kwargs)
            self.frames += 1
            if self.armed and self.outcome is None and self.memory[0xD057]:
                player_hp = self.memory[0xD015] * 256 + self.memory[0xD016]
                opponent_hp = self.memory[0xCFE6] * 256 + self.memory[0xCFE7]
                if player_hp == 0 or opponent_hp == 0:
                    self.outcome = (
                        "draw"
                        if player_hp == opponent_hp == 0
                        else ("loss" if player_hp == 0 else "win")
                    )
                    self.terminal = {"player_hp": player_hp, "opponent_hp": opponent_hp}
        return True


def validate_start(observation):
    legal_moves(observation)
    battle = observation["battle"]
    starters = {"BULBASAUR", "CHARMANDER", "SQUIRTLE"}
    if (
        battle["kind"] != "trainer"
        or len(observation["party"]) != 1
        or observation["location"]["map_key"] != "OAKS_LAB"
        or any(
            battle[side]["species"] not in starters or battle[side]["hp"] <= 0
            for side in ("player", "opponent")
        )
    ):
        raise ValueError("Expected a live single-starter rival battle in Oak's lab")


def prepare(args):
    args.fixtures.mkdir(parents=True, exist_ok=False)
    cases = []
    setup = [("development", "charmander", 0)] + [
        ("evaluation", starter, delay)
        for starter in ("bulbasaur", "charmander", "squirtle")
        for delay in (37, 113)
    ]
    game = PyBoy(str(args.rom), window="null", sound_emulated=False)
    try:
        game.set_emulation_speed(0)
        for split, starter, delay in setup:
            with args.save.open("rb") as saved:
                game.load_state(saved)
            session = BattleMonitor(game, limit=100000)
            session.tick(1 + delay)
            state = PokemonGameState(session)
            controller = AutonomousController(session, state, starter=starter)
            try:
                controller.go_to("ROUTE_1")
            except BattleInterrupt:
                pass
            agent = AgentInterface(session, state, navigation=controller)
            if not agent.battle.is_in_battle() or not agent.battle.wait_for_turn(timeout=6000):
                raise RuntimeError("Fixture setup did not reach the first rival battle")
            observation = agent.observe()
            validate_start(observation)
            name = f"{split}-{starter}-{delay}"
            path = args.fixtures / f"{name}.state"
            with path.open("xb") as saved:
                game.save_state(saved)
            cases.append(
                {
                    "id": name,
                    "split": split,
                    "state": path.name,
                    "sha256": digest(path),
                    "starter": starter,
                    "delay_frames": delay,
                    "initial_observation": observation,
                }
            )
            print("Prepared", name, flush=True)
    finally:
        game.stop(save=False)
    if len({c["sha256"] for c in cases}) != len(cases):
        raise ValueError("Duplicate checkpoint bytes; timing did not create distinct states")
    write_json(
        args.fixtures / "manifest.json",
        {
            "protocol": PROTOCOL,
            "source_save_sha256": digest(args.save),
            "rom_sha256": digest(args.rom),
            "cases": cases,
            "provenance": "Natural button-driven setup; no RAM writes. Delay is not an RNG seed.",
        },
    )


def run(args):
    manifest_path = args.fixtures / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["protocol"] != PROTOCOL or manifest["rom_sha256"] != digest(args.rom):
        raise ValueError("Fixture protocol/ROM mismatch")
    cases = [c for c in manifest["cases"] if c["split"] == args.split]
    if not cases:
        raise ValueError("No cases in requested split")
    for case in cases:
        if digest(args.fixtures / case["state"]) != case["sha256"]:
            raise ValueError("Checkpoint digest mismatch")
    args.output.mkdir(parents=True, exist_ok=True)
    config = {
        "protocol": PROTOCOL,
        "model": args.model,
        "split": args.split,
        "manifest_sha256": digest(manifest_path),
        "seed": args.seed,
        "max_decisions": args.max_decisions,
        "max_actions": 80,
        "frame_limit": 60000,
        "max_calls": args.max_calls,
        "prompt": PROMPT,
        "code_sha256": {
            p: digest(ROOT / p)
            for p in (
                "evaluation/battle.py",
                "scripts/battle_eval.py",
                "autonomous_controller/agent_interface.py",
                "autonomous_controller/battle_controller.py",
                "autonomous_controller/gemini_client.py",
            )
        },
    }
    config_path = args.output / "config.json"
    if config_path.exists():
        if json.loads(config_path.read_text(encoding="utf-8")) != config:
            raise ValueError("Run configuration changed; use a new output directory")
    else:
        write_json(config_path, config)
    results_path = args.output / "results.jsonl"
    results = (
        [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines()]
        if results_path.exists()
        else []
    )
    ledger = args.output / "requests.jsonl"
    used = len(ledger.read_text(encoding="utf-8").splitlines()) if ledger.exists() else 0
    client = GeminiClient(args.model, timeout=45) if "gemini" in args.policies else None
    game = PyBoy(str(args.rom), window="null", sound_emulated=False)
    abort = False
    try:
        game.set_emulation_speed(0)
        for case in cases:
            for policy_name in args.policies:
                if any(r["case"] == case["id"] and r["policy"] == policy_name for r in results):
                    continue
                if policy_name == "gemini" and used >= args.max_calls:
                    abort = True
                    break
                trace_path = args.output / f"{case['id']}-{policy_name}.jsonl"
                # Never silently replay an interrupted episode or overwrite its evidence.
                if trace_path.exists():
                    raise ValueError(
                        f"Incomplete episode trace: {trace_path}; use a new output directory"
                    )
                with (args.fixtures / case["state"]).open("rb") as saved:
                    game.load_state(saved)
                monitor = BattleMonitor(game)
                agent = AgentInterface(monitor, PokemonGameState(monitor))
                validate_start(agent.observe())
                monitor.armed = True
                episode_seed = args.seed + int(case["sha256"][:8], 16)
                with trace_path.open("x", encoding="utf-8") as trace:

                    def record(event):
                        trace.write(json.dumps(event) + "\n")
                        trace.flush()

                    def request(messages, schema):
                        nonlocal used
                        if used >= args.max_calls:
                            raise CallBudgetReached()
                        with ledger.open("a", encoding="utf-8") as stream:
                            stream.write(
                                json.dumps(
                                    {
                                        "case": case["id"],
                                        "call": used + 1,
                                        "utc": datetime.now(timezone.utc).isoformat(),
                                    }
                                )
                                + "\n"
                            )
                            stream.flush()
                        used += 1
                        record({"event": "request", "messages": messages, "schema": schema})

                    policy = {
                        "greedy": lambda: GreedyPolicy(),
                        "random": lambda: RandomPolicy(episode_seed),
                        "gemini": lambda: ModelPolicy(
                            client,
                            request,
                            lambda response: record({"event": "response", "response": response}),
                        ),
                    }[policy_name]()
                    record(
                        {
                            "event": "start",
                            "case": case["id"],
                            "policy": policy_name,
                            "checkpoint_sha256": case["sha256"],
                            "random_seed": episode_seed,
                        }
                    )
                    result = run_episode(
                        agent, monitor, policy, record, max_decisions=args.max_decisions
                    )
                    result.update(case=case["id"], policy=policy_name)
                    record({"event": "result", **result})
                results.append(result)
                with results_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(result) + "\n")
                write_json(args.output / "summary.json", summarize(results))
                print(
                    case["id"],
                    policy_name,
                    result["outcome"],
                    f"decisions={result['decisions']} calls={result['model_calls']}",
                    flush=True,
                )
                if result["outcome"] in ("api_error", "call_budget"):
                    abort = True
                    break
            if abort:
                break
    finally:
        game.stop(save=False)
    print(json.dumps(summarize(results), indent=2), flush=True)


def positive(value):
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("Must be positive")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "run"))
    parser.add_argument("--rom", type=Path, default=ROOT / "Pokemon_Red/Red.gb")
    parser.add_argument("--save", type=Path, default=ROOT / "saves/in-room-start.state")
    parser.add_argument("--fixtures", type=Path, default=ROOT / "status/battle-eval/fixtures")
    parser.add_argument("--output", type=Path, default=ROOT / "status/battle-eval/pilot")
    parser.add_argument(
        "--policies",
        nargs="+",
        choices=("greedy", "random", "gemini"),
        default=["greedy", "random", "gemini"],
    )
    parser.add_argument("--split", choices=("development", "evaluation"), default="evaluation")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--max-calls", type=positive, default=100)
    parser.add_argument("--max-decisions", type=positive, default=20)
    args = parser.parse_args()
    validate_rom(args.rom)
    if args.mode == "prepare":
        prepare(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
