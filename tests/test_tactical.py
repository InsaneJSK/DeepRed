"""Battle facts, richer decisions, and party-aware outcome accounting."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from autonomous_controller.agent_interface import AgentInterface
from evaluation.tactical import TacticalPolicy, legal_actions, payload, valid_action
from memory_state.battle_constants import Move
from memory_state.battle_data import effectiveness, load_battle_data, move_info
from scripts.tactical_eval import WildBattleMonitor


def test_ram_battle_details_and_gen_one_reference():
    memory = bytearray(65536)
    memory[0xD014] = 0xB0  # Charmander internal species index
    memory[0xD019] = memory[0xD01A] = 0x14  # Fire, duplicate type removed
    memory[0xD025:0xD027] = bytes([1, 44])  # Attack 300, big endian
    memory[0xD01C] = 52  # Ember
    memory[0xD02D] = 24
    memory[0xCD1A:0xCD20] = bytes([6, 7, 8, 7, 7, 7])
    agent = AgentInterface.__new__(AgentInterface)
    agent.gs = SimpleNamespace(mem=SimpleNamespace(read_byte=lambda address: memory[address]))
    before = bytes(memory)
    mon = agent._combatant(0xD014)
    assert mon["types"] == ["FIRE"] and mon["stats"]["attack"] == 300
    assert mon["stat_stages"]["attack"] == -1 and mon["stat_stages"]["speed"] == 1
    assert mon["moves"][0]["power"] == 40 and mon["moves"][0]["category"] == "special"
    assert bytes(memory) == before  # Observation is read-only.
    assert len(load_battle_data()["moves"]) == 165
    assert all(move_info(move.name).get("id") == move.value for move in Move)
    assert move_info("GUST")["type"] == "NORMAL"  # Gen I, not modern move typing.
    assert effectiveness("GHOST", ["PSYCHIC"]) == 0
    assert effectiveness("BUG", ["POISON"]) == 2
    assert effectiveness("FIRE", ["GRASS", "POISON"]) == 2
    assert effectiveness("ELECTRIC", ["GROUND"]) == 0
    assert effectiveness("NORMAL", ["NORMAL", "NORMAL"]) == 1
    assert effectiveness("UNKNOWN_99", ["FIRE"]) is None


def test_tactical_legal_actions_and_rules(subtests):
    def member(index, hp, kind):
        return {
            "index": index,
            "hp": hp,
            "max_hp": 30,
            "level": 10,
            "types": [kind],
            "stats": dict(attack=15, defense=15, speed=15, special=15),
            "moves": [
                {"index": 0, "name": "EMBER", "pp": 10, **move_info("EMBER")},
                {"index": 1, "name": "SCRATCH", "pp": 10, **move_info("SCRATCH")},
            ],
        }

    active, reserve, enemy = member(0, 3, "FIRE"), member(1, 30, "FIRE"), member(0, 30, "GRASS")
    observation = {
        "actions": ["fight", "switch", "use_item"],
        "party": [active, reserve],
        "inventory": [{"index": 0, "name": "POTION", "quantity": 2}],
        "battle": {
            "player": active,
            "opponent": enemy,
            "switch_options": [1],
            "active_party_index": 0,
        },
    }
    for scenario in ("heal", "forced_switch", "type_choice", "no_medicine"):
        with subtests.test(scenario=scenario):
            obs = deepcopy(observation)
            if scenario == "forced_switch":
                obs["actions"] = ["switch"]
                obs["party"][0]["hp"] = 0
            if scenario == "type_choice":
                obs["battle"]["player"]["hp"] = 30
                obs["actions"] = ["fight"]
            if scenario == "no_medicine":
                obs["inventory"] = []
            data = payload(obs, [])
            choice = TacticalPolicy().choose(data)
            assert valid_action(choice, data["legal_actions"])
            assert (
                choice["action"]
                == {
                    "heal": "use_item",
                    "forced_switch": "switch",
                    "type_choice": "fight",
                    "no_medicine": "switch",
                }[scenario]
            )
            if scenario == "type_choice":
                assert choice["move_index"] == 0  # super-effective Ember, rather than Scratch
    assert {"action": "use_item", "bag_index": 0, "party_index": 1} not in legal_actions(
        observation
    )
    assert not valid_action({"action": "fight", "move_index": True}, legal_actions(observation))


def test_party_aware_faint_oracle():
    game = Mock(memory=bytearray(65536))
    game.memory[0xD057], game.memory[0xD163] = 1, 2
    game.memory[0xD016] = 0  # Active fainted, but reserve survives.
    game.memory[0xD16D], game.memory[0xD199], game.memory[0xCFE7] = 0, 15, 20
    monitor = WildBattleMonitor(game)
    monitor.armed = True
    monitor.tick()
    assert monitor.outcome is None
    game.memory[0xCFE7] = 0
    monitor.tick()
    assert monitor.outcome == "win" and monitor.terminal["party_hp"] == [0, 15]
    monitor = WildBattleMonitor(game)
    monitor.armed = True
    game.memory[0xCFE7], game.memory[0xD199] = 10, 0
    monitor.tick()
    assert monitor.outcome == "loss"
