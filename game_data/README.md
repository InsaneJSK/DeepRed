# Pokemon Red reference data

[Project overview](../README.md) · [Navigation design](../NAVIGATION.md) · [Usage and testing](../docs/USAGE.md)

`pokemon_red.json` is the checked-in runtime bundle. It contains map tile IDs,
dimensions, walkability rules, tile-pair restrictions, warps, connections, and map
IDs. It contains no ROM image or player saves. Changing game state still comes
from live emulator RAM; this file does not supply live offscreen NPC positions.

Source: [pret/pokered](https://github.com/pret/pokered), revision
`e82e0ead5066c006ce43a8a4b3a5b7285a037143`. Supported Pokemon Red ROM SHA-1:
`ea9bcae617fdf159b045185467ae58b2e4a48b9a`.

The bundle records its schema version, source revision, supported ROM checksum,
and a SHA-256 digest of the canonical data payload. Runtime loading validates
the schema, digest, and grid dimensions. File paths are resolved relative to
the installed source tree, not the working directory.

## Optional regeneration

Only maintainers regenerating the data need a clean checkout of the pinned
source. It can live outside this repository. From the DeepRed project root:

```powershell
uv run python -m tools.export_game_data --pokered C:/path/to/pokered
uv run pytest
```

The exporter rejects unexpected revisions or modified tracked source files.
An intentional upstream migration requires `--expected-revision COMMIT` and
review of the regenerated data plus gameplay regressions. Output is deterministic.
To compare without replacing the bundled file, pass `--output status/candidate.json`.
The optional source parity test uses an ignored local `pokered/` checkout, when
present. Normal operation never imports `tools/import_terrain.py` or runs Git.

`autonomous_controller/build_world_graph.py` remains an offline importer helper;
its standalone JSON output is no longer used by the runtime. Controller and
terrain constructors accept an optional bundle path rather than a source-repo
or standalone-graph path.

## Battle reference

`battle.json` contains the 165 Gen I moves (numeric ID, type, power, nominal
accuracy, base PP, physical/special/status category and effect identifier) and
non-neutral type matchups. It uses the same pinned source revision above.
`memory_state/battle_data.py` validates its schema and payload digest, and serves
read-only facts to observations and policy comparisons. No checkout or network
request is needed at runtime.

The sources are [moves.asm](https://github.com/pret/pokered/blob/e82e0ead5066c006ce43a8a4b3a5b7285a037143/data/moves/moves.asm)
and [type_matchups.asm](https://github.com/pret/pokered/blob/e82e0ead5066c006ce43a8a4b3a5b7285a037143/data/types/type_matchups.asm).
To regenerate, save those two files from that revision locally, then run:

```powershell
uv run python -m tools.export_battle_data --moves status/battle-reference/moves.asm --matchups status/battle-reference/type_matchups.asm
```

The exporter checks both source hashes before parsing; Windows line endings are
normalized. `--output status/battle-candidate.json` permits a comparison without
replacing the bundle. Source hashes and the payload digest are recorded in the
output. Upstream's `PSYCHIC_M` move name is normalized to the application's
`PSYCHIC`; move IDs remain unchanged.

These are **Gen I** facts, including Normal-type Gust and the game's Ghost/Psychic
interaction. Categories follow the original type-based physical/special split.
Nominal accuracy is not an exact hit probability, and power alone does not model
fixed damage, multi-hit moves or other special effects. This reference is not a
complete damage simulator.

## Preserved limitations

Static geometry retains the existing movement limitations (no generalized
Surf/Cut/Strength/ledge planning or dynamic terrain). Special elevator/scripted
return destinations remain subject to the graph's existing limitations.

The source declares UNDERGROUND_PATH_NORTH_SOUTH as 4x24 blocks but supplies a
4x23 block file. The previous reader raised on this map. It is explicitly listed
under `unsupported_maps` and treated as unavailable terrain; no bytes are invented.
The optional parity check verifies that this exception remains explicit and
that all other exported terrain matches the source parser.
