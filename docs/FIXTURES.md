# Recreating local test fixtures

[Usage and tests](USAGE.md#testing) · [Starter comparison](EVALUATION.md) · [Tactical comparison](TACTICAL_EVALUATION.md)

The generator code is public; game binaries and generated snapshots remain local.
You supply the supported ROM and **one fresh bedroom checkpoint**, created as
described in the [README setup](../README.md#run-it-locally). Save before choosing
a starter, with dialogue and menus closed. No API key, model server or upstream
source checkout is required.

The [fixture generator](../scripts/prepare_fixtures.py) uses normal gameplay inputs,
including captures, shopping and taking damage. It does not patch RAM. It checks
the ROM revision and starting-state prerequisites, bounds setup loops and total
frames, and refuses to reuse an existing output directory. Your starting file
is opened read-only, and the emulator shuts down without saving cartridge RAM.

## Integration tests

From the project root, after `uv sync --locked`:

```powershell
uv run python -X utf8 scripts/prepare_fixtures.py integration --save Pokemon_Red/Red.gb.state --output status/test-fixtures
$env:DEEPRED_FIXTURES = (Resolve-Path status/test-fixtures).Path
uv run pytest
Remove-Item Env:DEEPRED_FIXTURES
```

This generates all three external save-state fixtures used by the integration
tests:

| File | How it is obtained | Tests that use it |
| --- | --- | --- |
| `in-room-start.state` | Reserializes the supplied bedroom save without gameplay inputs | Starter choice, nickname rejection, move selection, party and bag menus |
| `oak-room-battle.state` | Chooses Charmander and reaches the first rival battle through inputs | Parcel delivery, NPC interaction, shopping, healing and the catching tutorial |
| `wild-escape.state` | Finds a Route 1 encounter and verifies escape within two attempts, then saves the original pre-escape snapshot | Automatic fleeing without a model call or move/item consumption |

Some integration tests branch these natural fixtures with **in-memory test-only
edits** to isolate item, fainting and capture behavior. Those edits are not part
of fixture generation and are not saved back to your assets.

Without `DEEPRED_FIXTURES`, tests retain their existing default directory,
`saves/`. `DEEPRED_WILD_STATES` overrides just the escape fixtures with a list of
paths separated by `;` on Windows. For a ROM outside the default
`Pokemon_Red/Red.gb` path, pass `--rom PATH` to the generator and set
`$env:DEEPRED_ROM = "PATH"` for pytest. Remove that environment variable afterward
if you want to return to the default.

The optional upstream importer parity test can still skip without the pinned
source checkout. It is independent of these game fixtures. Unit tests need
neither the ROM nor any snapshots:

```powershell
uv run pytest -m "not integration and not source_data"
```

## Starter policy comparison

The existing [starter generator](../scripts/battle_eval.py) creates a development
case and six evaluation cases (three starters, two setup delays each):

```powershell
uv run python -X utf8 scripts/battle_eval.py prepare --save Pokemon_Red/Red.gb.state --fixtures status/starter-fixtures
```

This is separate from the single Charmander rival snapshot used by pytest. See
the [evaluation guide](EVALUATION.md) for running policies against its manifest.
The delay is a way to obtain different game states, not an emulator RNG seed.

## Tactical policy comparison

```powershell
uv run python -X utf8 scripts/prepare_fixtures.py tactical --save Pokemon_Red/Red.gb.state --output status/tactical-fixtures
```

This plays a longer scripted setup: choose Charmander, resolve battles, collect
and deliver Oak's parcel, buy balls, catch Spearow and Rattata, train Charmander
until it learns Ember, then reach Pewter, heal and buy three Potions. It creates
intermediate `supplied-team.state`, `trained-team.state` and
`team-with-potions.state` checkpoints.

Next it finds a Caterpie encounter in Viridian Forest and creates
`type-choice.state`, `reserve-active.state`, `low-hp.state` and
`forced-switch.state`. Rattata takes damage while using Tail Whip; this also
changes the opponent's Defense. These four saves are **related states from one
encounter**, not independent trials. Setup is scripted, not LLM story planning.

Run the local policies without making any model requests:

```powershell
uv run python -X utf8 scripts/tactical_eval.py --states status/tactical-fixtures/type-choice.state status/tactical-fixtures/reserve-active.state status/tactical-fixtures/low-hp.state status/tactical-fixtures/forced-switch.state --provenance natural --policies scripted random --output status/tactical-replay
```

If you created or modified the starting save synthetically, use
`--provenance synthetic` or `unverified` instead. Input-driven generation cannot
establish how a supplied source save was originally produced. See the
[tactical protocol](TACTICAL_EVALUATION.md) for cloud comparisons and limits.

## Reproducibility and recovery

`manifest.json` records the input/output SHA-256 hashes, code/data hashes, Python
and PyBoy versions, observations, frame count and completion status. Controller
diagnostics go into `controller.log`; the terminal prints progress. Treat only
`complete: true` as a completed generation run.

With the same supplied bedroom save and environment, verification produced
identical hashes across repeated integration runs and repeated tactical runs.
The generated integration fixtures passed all four real-emulator test functions;
the full suite reported **51 passed, one optional source-data check skipped**.
All four tactical scenarios also replayed successfully with the local policies.

**A different starting save can produce different encounters, levels and RNG.**
Generating a bedroom save manually does not reproduce another person's exact
snapshot. The scripts recreate the required conditions; they do not promise the
historical benchmark's exact hashes or results. In particular, the published
tactical smoke test used an older source save and preparation procedure. Preserve
its archived results separately from new runs.

If a setup budget is exhausted or a prerequisite fails, the command exits with
an error and preserves completed intermediate saves and diagnostics. It does
not loop indefinitely or quietly replace missing scenarios. Retry with a **new
output directory**. Tactical generation can resume from a completed stage:

```powershell
uv run python -X utf8 scripts/prepare_fixtures.py tactical --save status/tactical-fixtures/trained-team.state --from-stage trained-team --output status/tactical-retry
```

Other resume stages are `supplied-team` and `team-with-potions`; the default is
`bedroom`. Use an actual checkpoint for that stage, with dialogue closed and
the required party and inventory intact. Captures and navigation depend on game
state, so unusual source saves may need manual preparation rather than repeated
identical retries.

The integration generator intentionally selects an encounter known to support
the escape regression's two-attempt contract. It does not measure general escape
success rates. Likewise, the tactical fixtures exercise specific control flows;
they are not a broad benchmark of Pokémon strategy.
