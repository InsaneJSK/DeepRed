# Fight, switch and heal: tactical smoke test

[Project overview](../README.md) · [Starter comparison](EVALUATION.md) · [Battle observations](USAGE.md#battle-observations)

This extends the evaluator beyond choosing a starter's damaging move. Policies
can fight, switch to a healthy reserve, and use supported HP medicine on a living,
damaged party member. They receive the same RAM observations, move/type facts,
legal actions and recent outcomes. The normal gameplay interface also exposes
these richer observations to Ollama and Gemini.

**The current result validates the interface, not general LLM superiority.** Four
related checkpoints from one easy encounter all ended in wins for every policy.
They are development smoke tests, not independent held-out trials.

## Natural checkpoints

The team was built through controller button inputs: deliver Oak's parcel, buy
Poké Balls, catch Spearow and Rattata on Route 22, train Charmander until it learns
Ember, travel through Viridian Forest, heal in Pewter City and buy three Potions.
No RAM edits created the team, inventory, moves or checkpoint conditions. This
setup was scripted; it is **not** evidence that the LLM planned those story tasks.

The evaluated encounter is a level-3 Caterpie in Viridian Forest. The party is
level-11 Charmander, level-3 Spearow and level-4 Rattata. Four saves were made:

| Checkpoint | Starting condition |
| --- | --- |
| Type choice | Charmander active; Scratch, Growl and Ember available |
| Reserve active | Rattata switched in through the menu; 13/16 HP |
| Low HP | Rattata at 2/16 HP after using Tail Whip while taking attacks |
| Forced switch | Rattata fainted; Charmander and Spearow still healthy |

These are successive states of **one encounter**, not four independent battles.
Repeated Tail Whip also lowered Caterpie's Defense in the later states: low HP
does not automatically imply that healing is the best choice. An earlier Kakuna
encounter only used Harden and could not produce damage scenarios; it was not
evaluated. Caterpie was selected for its ability to attack, before comparing
policy outcomes. Full setup scripts, manifests and saves remain local in ignored
`status/rich-battle-collection/`.

## Policies and controls

- **Gemini 3.5 Flash Lite:** one validated JSON action per call, temperature zero,
  five-second request pacing, no retries or model fallback.
- **Scripted:** estimates damage using types, STAB, stats, power and nominal
  accuracy; selects attacks, heals at low HP, and switches using a survival score.
  Its rules are in [tactical.py](../evaluation/tactical.py).
- **Random:** seeded uniform selection from exactly the same legal actions,
  including available switches and medicine. One rollout per checkpoint.

Each policy reloads the identical checkpoint. No fleeing, capture or automatic
combat policy is enabled. Compulsory text advances automatically. Each episode
has limits of 30 decisions, 120 total actions and 60,000 emulator frames. The
cloud batch has a durable 60-attempt cap, debited before each network request.
Emulation pauses during inference; wall-clock request latency does not advance RNG.

The oracle watches emulator frames for the wild opponent reaching zero HP or the
entire party reaching zero HP. An active Pokémon fainting with healthy reserves
is **not** a loss. Other endings and exhausted budgets are recorded separately.
The tested family has no recoil or residual status damage. The first-faint oracle
is not validated for delayed double knockouts, or trainer teams with multiple
opponents; those require additional outcome handling before evaluation.

The damage estimate is a transparent heuristic, not a battle simulator. It omits
critical hits, exact integer rounding and damage variance, accuracy/evasion stage
effects, and special damage formulas. Stored reserve stats are not a full model
of their effective stats after switching. These limitations are not hidden model
advantages: every policy has access to the same facts, and the script's rules are
public.

## Observed results — 30 November 2026

| Policy | Wins | Total decisions | Potions used | New faints | Model calls |
| --- | --- | --- | --- | --- | --- |
| Gemini 3.5 Flash Lite | 4/4 | 8 | 0 | 0 | 8 |
| Scripted | 4/4 | 8 | 1 | 0 | 0 |
| Random | 4/4 | 28 | 4 | 0 | 0 |

The Potion counts sum separate replays; each replay begins with three Potions.
The already-fainted Rattata in the forced-switch checkpoint is excluded from
**new** faints.

| Checkpoint | Scripted decisions | Random decisions | Gemini decisions |
| --- | --- | --- | --- |
| Type choice | 1 | 21 | 1 |
| Reserve active | 2 | 4 | 3 |
| Low HP | 3 | 1 | 2 |
| Forced switch | 2 | 2 | 2 |

Gemini used Ember in the type-choice case, stayed with Rattata and used Tackle in
the reserve-active case, and switched to Charmander then used Ember in both the
low-HP and forced-switch cases. The scripted policy used a Potion in the low-HP
case. Random won that case with one Tackle against the weakened Defense.

There were no API, invalid-action or controller errors. The cloud run used
**8 calls, 22,271 input tokens and 154 output tokens**. All three policies won
every case. Gemini conserved one Potion relative to this script in this fixture
family; this observation does not establish better general strategy or statistical
significance. Charmander was substantially stronger than the opponent.

[tactical-smoke.json](../evaluation/results/tactical-smoke.json) contains paired
results, action sequences, checkpoint hashes and the frozen configuration. Raw
logs stay in ignored `status/tactical-eval/smoke-v1/`. The earlier starter pilot is
preserved separately. A stronger comparison needs additional independent battle
families and multiple preregistered rollouts, without tuning policies on their
evaluation outcomes.

## Run with your own checkpoints

To generate a complete family automatically from your own bedroom save, use the
public [fixture generator](FIXTURES.md#tactical-policy-comparison). It creates the
team, buys supplies and records the four scenario types through gameplay inputs.
The generated family need not match this archived run's exact levels or RNG.

Alternatively, use the human CLI's `/save` at an actionable wild-battle menu or forced-switch
prompt. The starter evaluator's saves are trainer battles and cannot be used here.
ROMs and checkpoints are not distributed.

```powershell
uv run python -X utf8 scripts/tactical_eval.py --states saves/type-choice.state saves/low-hp.state --provenance natural --output status/tactical-eval/my-run --policies scripted random
```

`--provenance natural` is your declaration about how the saves were produced;
the script cannot detect historical RAM edits. Leave the default `unverified`
or use `synthetic` if appropriate. Filenames must have unique stems.

After [setting your Gemini key](USAGE.md#gemini-cloud-inference), add its results
using the same checkpoint list, configuration and output directory:

```powershell
uv run python -X utf8 scripts/tactical_eval.py --states saves/type-choice.state saves/low-hp.state --provenance natural --output status/tactical-eval/my-run --policies gemini --max-calls 60
```

The local-policy command makes no network calls. The cloud command sends only
structured observations, action history and schemas. Check your account's model
access and quota; an attempt cap is not a guarantee of free billing.

`config.json` freezes checkpoint, ROM, code/data hashes, prompt, seed and budgets.
Completed cases are skipped when repeating the identical command. Changed code
or configuration requires a new output directory. An interrupted partial trace
is preserved and not silently overwritten; inspect it before starting a new run.
`results.jsonl` records decisions, outcomes, HP, items, new faints and token usage;
`requests.jsonl` accounts for cloud attempts across resumptions.
