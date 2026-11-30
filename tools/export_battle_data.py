"""Generate the small battle-reference bundle from pinned pokered source files."""

import argparse
import hashlib
import json
import re
from pathlib import Path

REVISION = "e82e0ead5066c006ce43a8a4b3a5b7285a037143"
EXPECTED_HASHES = {
    "moves": "a2cf3e1ec6bf4b5caaeeec974967691c9eb47923d1e7432fb0267ba7d3a5931f",
    "matchups": "f7f2286029d4fe64c80ed6cc5f5c75ec1f1b8903a9eabd171deab49e23228d39",
}
SPECIAL_TYPES = {"FIRE", "WATER", "GRASS", "ELECTRIC", "ICE", "PSYCHIC", "DRAGON"}


def build(moves_path, matchups_path):
    for kind, path in (("moves", moves_path), ("matchups", matchups_path)):
        # Normalize Windows line endings before checking the pinned upstream files.
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != EXPECTED_HASHES[kind]:
            raise ValueError(f"Unexpected {kind} reference; use the pinned source revision")
    moves = {}
    for line in moves_path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s+move\s+(\w+),\s*(\w+),\s*(\d+),\s*(\w+),\s*(\d+),\s*(\d+)", line)
        if not match:
            continue
        name, effect, power, kind, accuracy, pp = match.groups()
        # Upstream disambiguates the move from its type constant.
        if name == "PSYCHIC_M":
            name = "PSYCHIC"
        kind = kind.replace("PSYCHIC_TYPE", "PSYCHIC")
        moves[name] = {
            "id": len(moves) + 1,
            "type": kind,
            "power": int(power),
            "accuracy_percent": int(accuracy),
            "base_pp": int(pp),
            "category": "status"
            if int(power) == 0
            else ("special" if kind in SPECIAL_TYPES else "physical"),
            "effect": effect,
        }
    if len(moves) != 165:
        raise ValueError("Expected the 165 Gen I moves")
    matchups = {}
    for line in matchups_path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s+db\s+(\w+),\s*(\w+),\s*(\w+)", line)
        if match:
            attack, defend, factor = match.groups()
            attack, defend = (t.replace("PSYCHIC_TYPE", "PSYCHIC") for t in (attack, defend))
            matchups.setdefault(attack, {})[defend] = {
                "NO_EFFECT": 0,
                "NOT_VERY_EFFECTIVE": 0.5,
                "SUPER_EFFECTIVE": 2,
            }[factor]
    data = {"moves": moves, "type_matchups": matchups}
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return {
        "schema_version": 1,
        "metadata": {
            "source": "https://github.com/pret/pokered",
            "revision": REVISION,
            "source_sha256": {
                p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                for p in (moves_path, matchups_path)
            },
            "data_sha256": hashlib.sha256(canonical).hexdigest(),
        },
        "data": data,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--moves", type=Path, required=True)
    parser.add_argument("--matchups", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("game_data/battle.json"))
    args = parser.parse_args()
    args.output.write_text(
        json.dumps(build(args.moves, args.matchups), indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
