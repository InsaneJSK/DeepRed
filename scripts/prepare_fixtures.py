"""Generate local integration or tactical fixtures through bounded gameplay inputs."""

import argparse
import hashlib
import json
import sys
from contextlib import redirect_stdout
from importlib.metadata import version
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyboy import PyBoy

from autonomous_controller.agent_interface import AgentInterface
from autonomous_controller.emulator_session import EmulatorSession
from autonomous_controller.game_data import validate_rom
from autonomous_controller.interrupt_handler import BattleInterrupt
from evaluation.tactical import TacticalPolicy, payload
from memory_state.game_state import PokemonGameState


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_source(observation, stage):
    """Check visible prerequisites, without claiming to prove historical provenance."""
    require(observation["decision"] == "overworld", "Start outside battle/dialogue/menus")
    party = observation["party"]
    if stage == "bedroom":
        require(
            observation["location"]["map_key"] == "REDS_HOUSE_2F" and not party,
            "Use a fresh bedroom checkpoint before choosing a starter",
        )
        return
    require(party and party[0]["species"] == "CHARMANDER", "Party slot 0 must be Charmander")
    if stage in ("trained-team", "team-with-potions"):
        require(
            {"SPEAROW", "RATTATA"} <= {p["species"] for p in party}
            and any(m["id"] == 52 for m in party[0]["moves"]),
            "Need Charmander with Ember, plus Spearow and Rattata",
        )
        require(all(p["hp"] > 0 for p in party), "Heal fainted party members before resuming")
    if stage == "team-with-potions":
        require(
            any(i["name"] == "POTION" and i["quantity"] >= 3 for i in observation["inventory"]),
            "Need at least three Potions",
        )


class SetupSession(EmulatorSession):
    def __init__(self, game):
        super().__init__(game)
        self.frames = 0

    def tick(self, count=1, *args, **kwargs):
        if self.frames + count > 2_000_000:
            raise TimeoutError("Fixture setup exceeded two million emulator frames")
        self.frames += count
        return super().tick(count, *args, **kwargs)


class Preparation:
    def __init__(self, game, output, manifest, progress):
        self.game, self.output, self.manifest, self.progress = game, output, manifest, progress
        self.session = SetupSession(game)
        self.agent = AgentInterface(self.session, PokemonGameState(self.session))
        self.policy = TacticalPolicy()

    def note(self, message):
        print(message, file=self.progress, flush=True)
        print(message, flush=True)

    def write_manifest(self):
        (self.output / "manifest.json").write_text(
            json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8"
        )

    def snapshot(self):
        stream = BytesIO()
        self.game.save_state(stream)
        return stream.getvalue(), self.agent.observe()

    def restore(self, data):
        self.game.load_state(BytesIO(data))
        self.agent = AgentInterface(self.session, PokemonGameState(self.session))

    def save(self, name, description, snapshot=None):
        data, observation = snapshot if snapshot is not None else self.snapshot()
        path = self.output / f"{name}.state"
        with path.open("xb") as stream:
            stream.write(data)
        self.manifest["cases"].append(
            dict(
                id=name,
                file=path.name,
                description=description,
                sha256=hashlib.sha256(data).hexdigest(),
                observation=observation,
            )
        )
        self.write_manifest()
        self.note(f"Saved {path.name}")

    def settle(self):
        for _ in range(20):
            if self.agent.observe()["actions"] != ["advance"]:
                return
            result = self.agent.execute({"action": "advance"})
            require(result["status"] == "completed", f"Dialogue failed: {result['detail']}")
        raise RuntimeError("Dialogue setup budget exhausted")

    def act(self, action, **arguments):
        result = self.agent.execute({"action": action, **arguments})
        require(
            result["status"] in ("completed", "submitted", "interrupted"),
            f"{action} failed: {result['status']}: {result['detail']}",
        )
        self.settle()
        return result

    def finish_battle(self, capture=False):
        self.settle()
        for _ in range(40):
            observation = self.agent.observe()
            if not observation["battle"]["active"]:
                return
            missing = {"SPEAROW", "RATTATA"} - {p["species"] for p in observation["party"]}
            ball = next((i for i in observation["inventory"] if "BALL" in i["name"]), None)
            if (
                capture
                and ball
                and observation["decision"] == "battle"
                and observation["battle"]["kind"] == "wild"
                and observation["battle"]["opponent"]["species"] in missing
            ):
                # Throw before attacking: a trained starter can knock out a low-level target.
                self.act("use_item", bag_index=ball["index"])
            else:
                self.act(**self.policy.choose(payload(observation, [])))
        raise RuntimeError("Battle setup budget exhausted")

    def travel(self, destination):
        for _ in range(40):
            self.settle()
            observation = self.agent.observe()
            if observation["decision"] == "starter":
                self.act("choose_starter", pokemon="charmander")
                continue
            if observation["battle"]["active"]:
                self.finish_battle()
                continue
            result = self.agent.execute({"action": "navigate", "destination": destination})
            if result["status"] == "completed":
                self.settle()
                return
            require(
                result["status"] in ("interrupted", "blocked"),
                f"Travel to {destination} failed: {result['detail']}",
            )
        raise RuntimeError(f"Travel setup budget exhausted: {destination}")

    def heal(self, city="VIRIDIAN"):
        self.travel(f"{city}_POKECENTER")
        self.act("interact", object_slot=1)
        self.choose("Heal")
        require(
            all(p["hp"] == p["max_hp"] for p in self.agent.observe()["party"]),
            "Nurse did not restore the party",
        )

    def choose(self, label):
        menu = self.agent.observe()["menu"]
        options = menu["options"] if menu else []
        match = next((o for o in options if o["name"].upper() == label.upper()), None)
        require(match is not None, f"Expected menu option {label}; got {options}")
        self.act("choose", option_index=match["index"])

    def buy(self, city, item, amount):
        before = sum(i["quantity"] for i in self.agent.observe()["inventory"] if i["name"] == item)
        self.travel(f"{city}_MART")
        self.act("interact", object_slot=1)
        self.choose("Buy")
        self.choose(item)
        self.act("quantity", amount=amount)
        self.choose("Yes")
        self.act("cancel")
        self.choose("Quit")
        after = sum(i["quantity"] for i in self.agent.observe()["inventory"] if i["name"] == item)
        require(after == before + amount, f"Purchase of {item} did not complete")

    def encounter(self, destination, offset=0):
        self.travel(destination)
        tile = 0x20 if destination == "VIRIDIAN_FOREST" else 0x52
        points = [
            (x, y)
            for y, row in enumerate(self.agent.navigation.rom_pass.tiles(destination))
            for x, value in enumerate(row)
            if value == tile and (destination != "ROUTE_22" or x >= 30)
        ]
        require(points, f"No supported grass in {destination}")
        for step in range(100):
            try:
                self.agent.navigation.navigate_to_tile(
                    *points[(step * 17 + offset * 7) % len(points)]
                )
            except BattleInterrupt:
                pass
            if self.agent.battle.is_in_battle():
                self.settle()
                return
        raise RuntimeError(f"No encounter within the grass-walking budget: {destination}")

    def rival(self):
        for _ in range(20):
            self.settle()
            observation = self.agent.observe()
            if observation["battle"]["active"]:
                require(
                    observation["location"]["map_key"] == "OAKS_LAB"
                    and observation["battle"]["kind"] == "trainer"
                    and observation["decision"] == "battle",
                    "Did not reach the first rival battle",
                )
                return
            if observation["decision"] == "starter":
                self.act("choose_starter", pokemon="charmander")
            else:
                result = self.agent.execute({"action": "navigate", "destination": "ROUTE_1"})
                require(result["status"] in ("interrupted", "blocked"), "Starter setup failed")
        raise RuntimeError("Starter setup budget exhausted")

    def integration(self):
        self.save("in-room-start", "Supplied fresh bedroom save, reserialized without game inputs.")
        self.rival()
        self.save("oak-room-battle", "Natural Charmander-versus-rival battle at its first menu.")
        self.finish_battle()
        self.heal()
        for attempt in range(10):
            self.encounter("ROUTE_1", attempt)
            original = self.snapshot()
            before = original[1]
            require(before["battle"]["kind"] == "wild", "Expected wild encounter")
            for _ in range(2):
                self.act("run")
                if not self.agent.observe()["battle"]["active"]:
                    break
            after = self.agent.observe()
            if (
                after["decision"] == "overworld"
                and after["party"][0]["moves"] == before["party"][0]["moves"]
                and after["inventory"] == before["inventory"]
            ):
                self.save(
                    "wild-escape",
                    "Natural wild encounter verified to escape within two attempts; original state saved.",
                    original,
                )
                return
            self.finish_battle()
            self.heal()
        raise RuntimeError("No qualifying two-attempt escape fixture within ten encounters")

    def supplies(self):
        self.travel("VIRIDIAN_MART")
        # Arrival can precede the clerk's entry script; departing advances it.
        self.travel("OAKS_LAB")
        require(
            any("PARCEL" in i["name"] for i in self.agent.observe()["inventory"]),
            "Mart did not hand over Oak's parcel; use a fresh starting save",
        )
        self.act("interact", object_slot=5)
        require(
            not any("PARCEL" in i["name"] for i in self.agent.observe()["inventory"]),
            "Parcel delivery did not finish",
        )
        self.buy("VIRIDIAN", "POKé BALL", 8)
        self.heal()
        self.save(
            "supplied-team", "Delivered parcel, bought eight balls and healed through inputs."
        )

    def train(self):
        for number in range(60):
            observation = self.agent.observe()
            known = {p["species"] for p in observation["party"]}
            lead = observation["party"][0]
            if {"SPEAROW", "RATTATA"} <= known and any(m["id"] == 52 for m in lead["moves"]):
                self.heal()
                self.save(
                    "trained-team", "Naturally caught reserves and trained Charmander with Ember."
                )
                return
            if lead["hp"] < lead["max_hp"] * 0.65 or not any(
                m["pp"] >= 5 for m in lead["moves"] if m.get("power", 0) > 0
            ):
                self.heal()
            if not {"SPEAROW", "RATTATA"} <= known:
                require(
                    any(
                        "BALL" in i["name"] and i["quantity"] > 0 for i in observation["inventory"]
                    ),
                    "Capture balls exhausted; supply a new checkpoint with more balls",
                )
            self.encounter("ROUTE_22" if not {"SPEAROW", "RATTATA"} <= known else "ROUTE_1", number)
            self.finish_battle(capture=True)
            self.note(
                f"Training encounter {number + 1}: "
                + str([(p["species"], p["level"], p["hp"]) for p in self.agent.observe()["party"]])
            )
        raise RuntimeError("Capture/training budget exhausted")

    def potions(self):
        self.heal("PEWTER")
        self.buy("PEWTER", "POTION", 3)
        self.save(
            "team-with-potions", "Reached Pewter, healed and bought three Potions through inputs."
        )

    def scenarios(self):
        for number in range(20):
            self.encounter("VIRIDIAN_FOREST", number)
            observation = self.agent.observe()
            if observation["battle"]["opponent"]["species"] != "CATERPIE":
                self.finish_battle()
                continue
            reserve = next(p for p in observation["party"] if p["species"] == "RATTATA")
            snapshots = {"type-choice": self.snapshot()}
            self.act("switch", party_index=reserve["index"])
            snapshots["reserve-active"] = self.snapshot()
            for _ in range(30):
                observation = self.agent.observe()
                if observation["decision"] == "switch":
                    snapshots["forced-switch"] = self.snapshot()
                    break
                require(observation["decision"] == "battle", "Unexpected damage-setup decision")
                player = observation["battle"]["player"]
                if "low-hp" not in snapshots and 0 < player["hp"] <= max(4, player["max_hp"] * 0.3):
                    snapshots["low-hp"] = self.snapshot()
                move = next(
                    (m for m in player["moves"] if m.get("power") == 0 and m["pp"] > 0), None
                )
                if move is None:
                    break
                self.act("fight", move_index=move["index"])
            if set(snapshots) == {"type-choice", "reserve-active", "low-hp", "forced-switch"}:
                descriptions = {
                    "type-choice": "Unmodified Caterpie encounter with Fire, Flying and Normal attack options.",
                    "reserve-active": "Rattata switched into battle through the party menu.",
                    "low-hp": "Rattata damaged by enemy attacks while using Tail Whip; enemy Defense also lowered.",
                    "forced-switch": "Rattata fainted through normal turns, with healthy reserves remaining.",
                }
                for name, snapshot in snapshots.items():
                    self.save(name, descriptions[name], snapshot)
                return
            self.note("Candidate skipped: did not produce all four required conditions.")
            self.finish_battle()
            self.heal("PEWTER")
        raise RuntimeError("No complete tactical fixture family within twenty encounters")


def prepare(args):
    validate_rom(args.rom)
    source_hash = digest(args.save)
    require(
        args.kind == "tactical" or args.from_stage == "bedroom", "Integration needs a bedroom save"
    )
    # Fail before touching assets or opening the emulator if this output already exists.
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "schema_version": 1,
        "kind": args.kind,
        "from_stage": args.from_stage,
        "complete": False,
        "source_sha256": source_hash,
        "rom_sha256": digest(args.rom),
        "pyboy_version": version("pyboy"),
        "python_version": sys.version.split()[0],
        "generator_sha256": digest(__file__),
        "code_sha256": {
            str(path.relative_to(ROOT).as_posix()): digest(path)
            for path in sorted(
                [
                    path
                    for folder in ("autonomous_controller", "memory_state", "evaluation")
                    for path in (ROOT / folder).glob("*.py")
                ]
                + [
                    ROOT / "game_data/pokemon_red.json",
                    ROOT / "game_data/battle.json",
                    ROOT / "uv.lock",
                ]
            )
        },
        "provenance": "Button-driven generation; no RAM writes. Source-save history is user supplied.",
        "cases": [],
    }
    progress = sys.stdout
    with (args.output / "controller.log").open("x", encoding="utf-8") as log, redirect_stdout(log):
        game = PyBoy(str(args.rom), window="null", sound_emulated=False)
        try:
            game.set_emulation_speed(0)
            with args.save.open("rb") as stream:
                game.load_state(stream)
            setup = Preparation(game, args.output, manifest, progress)
            setup.write_manifest()
            validate_source(setup.agent.observe(), args.from_stage)
            if args.kind == "integration":
                setup.integration()
            else:
                stages = ("bedroom", "supplied-team", "trained-team", "team-with-potions")
                start = stages.index(args.from_stage)
                if start == 0:
                    setup.supplies()
                if start <= 1:
                    setup.train()
                if start <= 2:
                    setup.potions()
                setup.scenarios()
            require(digest(args.save) == source_hash, "Source checkpoint unexpectedly changed")
            manifest.update(complete=True, frames=setup.session.frames)
            setup.write_manifest()
            setup.note(f"Complete: {args.output / 'manifest.json'}")
        finally:
            game.stop(save=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("integration", "tactical"))
    parser.add_argument("--save", type=Path, required=True)
    parser.add_argument("--rom", type=Path, default=ROOT / "Pokemon_Red/Red.gb")
    parser.add_argument("--output", type=Path, default=ROOT / "status/generated-fixtures")
    parser.add_argument(
        "--from-stage",
        choices=("bedroom", "supplied-team", "trained-team", "team-with-potions"),
        default="bedroom",
    )
    args = parser.parse_args()
    try:
        prepare(args)
    except (ValueError, RuntimeError, TimeoutError, OSError) as error:
        parser.exit(
            1,
            f"Preparation stopped: {error}\nInspect {args.output}/controller.log; use a new output directory to retry.\n",
        )


if __name__ == "__main__":
    main()
