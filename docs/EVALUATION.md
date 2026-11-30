# Battle policy comparison

[Project](../README.md) · [Usage](USAGE.md)

This pilot asks whether a Gemini policy selects moves more successfully than a
simple scripted policy or random selection in the **first rival battle**. It does
not evaluate full-game planning, navigation, switching, items, or broad battle
strategy. Each policy uses DeepRed's same RAM observations and battle controller.

## Protocol: starter-moves-v1

- Natural gameplay generates one development checkpoint and six evaluation
  checkpoints: Bulbasaur, Charmander, and Squirtle against their rival counterpart,
  each with 37 or 113 idle frames before the initial journey. No RAM is edited.
- Development uses Charmander with no added delay. Policies and prompt are frozen
  before evaluation; development outcomes are excluded from the reported scores.
- All evaluation checkpoints come from the same bedroom save and battle family.
  Different checkpoint bytes/timings are **not proof of independent random seeds**.
  This is a paired pilot with six cases, not six independent game campaigns.
- Each policy starts from the exact same checkpoint bytes. Emulation does not tick
  while waiting for inference. Model latency therefore does not change game timing.
- Each policy sees the active combatants' RAM state, usable move actions, the same
  four-move reference, and up to six recent action outcomes. There is no destination
  instruction, automatic fleeing, or advice to always select a particular move.
- Only move selection is exposed. Mandatory battle text advances identically for
  all policies. Each episode allows 20 decision attempts, 80 total actions, and
  60,000 emulator frames.

**Greedy:** choose the usable move with the highest nominal power × accuracy;
break ties by lower slot index. Status moves have zero immediate-damage score.
This is a limited heuristic, not an optimal planner. In these starter battles it
usually selects the lone damaging move, which is a sensible baseline for this scope.

**Random:** uniformly sample usable moves with a reproducible Python RNG seed
derived from the configured seed and checkpoint digest. The random policy's seed
does not set the game's RNG. One random realization is run per checkpoint.

**Gemini:** `gemini-3.5-flash-lite`, temperature zero, the shared observation and
move reference, and an instruction to win, then prefer fewer turns and more HP.
Sampling is not guaranteed deterministic. Requests are paced five seconds apart.
Only one Gemini rollout per checkpoint is included in this pilot.

Move facts come from [pret/pokered's move table](https://github.com/pret/pokered/blob/master/data/moves/moves.asm):
Scratch (40 power, 100 nominal accuracy), Tackle (35, 95), Growl and Tail Whip
(status moves). All damage is Normal and neutral against these starters. The
heuristic is not an exact Gen I damage calculation. Unknown moves fail validation
rather than silently receiving invented statistics.

## Outcomes and evidence

A frame-by-frame monitor records the **first zero-HP combatant** while combat is
active. In this single-combatant setup, opponent fainting is a win, player fainting
is a loss, and simultaneous zero HP is a draw. This detects losing even if the
Oak-lab script subsequently heals the player. A battle flag clearing alone is not
accepted as a win. These are fainting milestones; the harness need not finish the
post-battle dialogue.

API errors, invalid responses/actions, controller errors, unverified battle ends,
and exhausted budgets are separate outcomes. Reports include wins over all
attempted episodes and wins over resolved battles, with both denominators shown.
Decision counts are **policy action attempts**, not engine turn counts. Calls on
failed episodes still count toward model usage. No failed run is silently replaced.

Run directories record configuration, source/checkpoint hashes, initial states,
per-action traces, exact model requests/responses, usage, and results. The cloud
request ledger is written before each attempt. The 100-call limit applies across
restarts using that output directory, not across different directories/accounts.
Do not run two writers against the same directory concurrently.

Existing completed episodes are skipped. Changed configuration/code is rejected.
A partial trace without a result requires inspection and a new output directory;
it is never silently replayed. An API error or global call-budget exhaustion stops
the batch. Existing API-failed episodes remain recorded when later runs continue.

## Reproduce

Use the supported ROM and a bedroom checkpoint as described in the README. The
following commands use the local convenience save `saves/in-room-start.state`;
pass `--save Pokemon_Red/Red.gb.state` to preparation if you used the README setup.
Fixture and run outputs stay in ignored `status/`; no game assets are distributed.

```powershell
uv run python -X utf8 scripts/battle_eval.py prepare
uv run python -X utf8 scripts/battle_eval.py run --split development --policies greedy random --output status/battle-eval/development
uv run python -X utf8 scripts/battle_eval.py run --policies greedy random
```

Prepare refuses to overwrite an existing fixture directory. Use `--fixtures PATH`
to create a separate set and pass the same path to subsequent runs.

After setting a free-tier Gemini key in PowerShell 7:

```powershell
$env:GEMINI_API_KEY = Read-Host "Gemini API key" -MaskInput
uv run python -X utf8 scripts/battle_eval.py run --policies gemini --max-calls 100
Remove-Item Env:GEMINI_API_KEY
```

All policies append to the same pilot results. `summary.json` separates policies
and outcomes. Free-tier eligibility is controlled by Google, not this script;
there is no automatic paid fallback. No model requests occur in unit tests.

```powershell
uv run pytest tests/test_battle_eval.py
```

The evaluator is in [evaluation/battle.py](../evaluation/battle.py); checkpoint
preparation and emulator monitoring are in [scripts/battle_eval.py](../scripts/battle_eval.py).

## Interpretation

### Recorded pilot: 2026-11-30

All 18 evaluation episodes resolved as wins or losses; there were no invalid
actions, API/controller errors, or exhausted budgets. Development episodes are
excluded. The Gemini response model version was `gemini-3.5-flash-lite`.

| Policy | Wins | Losses | Win rate | Model calls |
| --- | --- | --- | --- | --- |
| Gemini 3.5 Flash Lite | 5 | 1 | 83.3% (5/6) | 43 |
| Greedy power × accuracy | 5 | 1 | 83.3% (5/6) | 0 |
| Random usable move | 2 | 4 | 33.3% (2/6) | 0 |

| Checkpoint | Greedy | Random | Gemini | Gemini calls |
| --- | --- | --- | --- | --- |
| Bulbasaur, 37-frame delay | Loss | Loss | Loss | 6 |
| Bulbasaur, 113-frame delay | Win | Loss | Win | 6 |
| Charmander, 37-frame delay | Win | Win | Win | 7 |
| Charmander, 113-frame delay | Win | Win | Win | 6 |
| Squirtle, 37-frame delay | Win | Loss | Win | 7 |
| Squirtle, 113-frame delay | Win | Loss | Win | 11 |

Gemini and greedy selected identical move sequences in all six cases, with the
same terminal HP. Both averaged 7.4 move decisions on their five winning cases.
Random averaged 7.0 decisions on its **different, smaller set of two wins**; this
does not establish greater efficiency. Full paired counts, move sequences, terminal
HP, token usage and frozen configuration hashes are in
[starter-pilot.json](../evaluation/results/starter-pilot.json).

The cloud runs used 62,048 input tokens and 746 output tokens across 43 requests,
within the account's supplied free-tier allowance. Python 3.11.9 and PyBoy 2.7.0
were used. Raw logs and checkpoint files remain local under `status/battle-eval/`.
Because saves are not distributed, others can reproduce the procedure with their
own starting save but should not expect identical RNG states or numerical results.

**Finding: no observed advantage over this scripted policy.** The model reliably
selected the damaging move, and the script achieved the same outcomes without
inference. The higher observed win count than random is descriptive, not a claim
of statistical significance.

The public [fixture guide](FIXTURES.md) covers fresh integration fixtures and
tactical preparation as well as the starter generator used by this protocol.

The archived results above predate observation schema 2. New runs also receive
types, live stats, stages and bundled move facts. The evaluator checks code and
configuration hashes: use a **fresh output directory** for new runs, and do not
merge them into this archived pilot. The archived JSON preserves the configuration
that produced the published numbers.

A separate [tactical smoke test](TACTICAL_EVALUATION.md) exercises switching,
healing and type choices using naturally obtained wild-battle checkpoints. It
does not replace this baseline or establish stronger planning performance.

Results from this small, correlated fixture family cannot establish general LLM
superiority. Equal win rates do not show an advantage. More wins than random do
not imply improvement over a reasonable scripted policy. Expanding the evaluation
would require additional battle families, richer choices, independent checkpoints,
and more rollouts with the protocol fixed before measuring outcomes.
