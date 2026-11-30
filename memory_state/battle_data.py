"""Read-only battle facts and Gen I type matching; no emulator advancement."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def load_battle_data():
    bundle = json.loads(
        (Path(__file__).resolve().parents[1] / "game_data/battle.json").read_text(encoding="utf-8")
    )
    data = bundle["data"]
    digest = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if bundle["schema_version"] != 1 or digest != bundle["metadata"]["data_sha256"]:
        raise ValueError("Invalid battle-reference bundle")
    return data


def move_info(name):
    return dict(load_battle_data()["moves"].get(name.replace(" ", "_"), {}))


def effectiveness(attack_type, defending_types):
    if attack_type.startswith("UNKNOWN_"):
        return None
    table = load_battle_data()["type_matchups"]
    factor = 1.0
    for kind in set(defending_types):
        if kind.startswith("UNKNOWN_"):
            return None
        factor *= table.get(attack_type, {}).get(kind, 1)
    return factor
