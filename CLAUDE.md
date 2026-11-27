# ideascan: project context

Takes a plain-language app idea and returns a researched decision (Build,
Prototype risky part, Park) using the App Idea Scoring Rubric. Python prototype
(stdlib, 3.11+), structured like JobVetter so it can be ported to Swift later.
`README.md` is the user guide; `docs/adr/0001-*.md` is the design decision.

## Layout

- `ideascan.py`: the CLI and nothing else (arguments, `--ask`, exit codes).
- `ideascan_core/`: one module per job (map in its `__init__`): `config`,
  `textutil`, `llm` (backends and fallback chain), `card`, `appstore` (client and
  scan), `rubric` (gates, rows, decision), `scout` (`prepare` then `finalize`),
  `report`, `session` (run files: inputs + result, `--resume`, versioned).
- `review_rules.toml`: the App Review rule list (idea-level subset of Apple's
  guidelines, dated). Data, not tuning; the model names ids, the report lists them.
- `config.toml`: every tunable value. Rubric weights, gates and bands mirror the
  Ideas/Rubric sheet; change both together.
- `fixtures/scan_school_geofence_live.json`: REAL capture (2026-11-27); provenance
  in `fixtures/README.md`. `fixtures/scan_geofence.json`: SYNTHETIC, kept for the
  branches the real one lacks (paid apps, recent releases).
- `tests/`: unittest, offline. `make test`.

## Conventions (same as JobVetter)

- All tuning lives in `config.toml`; no thresholds or phrase lists in Python.
- Unknown is `None`, never 0. A row with no evidence reports "missing" and the
  decision reports a range.
- Model output is never trusted: JSON objects only, fields cleaned against the
  vocabularies, text-derived facts can be added to but not removed.
- Model failures are reported, never fatal. `--no-llm` is the fast path.
- Date signals read the injected clock (`--as-of`), never `now()` in scoring.
- Credentials: Keychain only.
- Report every row with its weight, source and reason.

## Before changing scoring

1. Run `make test`. 2. Add a test for the new behaviour. 3. If a rubric weight
or band changes, change the sheet too.

Mac-only scans swap the sensor row's label and anchors for `[rubric.mac_rows.sensor]`
("Desktop context need", scored from `[vocab.desktop]`). Same key, weight and
sheet column on purpose; `load_config` refuses a `mac_rows` weight.

The free-competitor gate has a core-job check (`[free_gate] core_job_share`): a
strong free app fails it only if it also mentions that share of the idea's
text-backed capability types. Ideas with no capability keep the old gate.

Run files (`ideascan_core/session.py`) are a persisted shape: bump `VERSION`
and migrate on any change. They hold unreleased ideas, so `[runs] dir` stays
outside the repo; tests point `IDEASCAN_RUNS_DIR` at a temp dir.

App Review rules are model-named and report-only by design (same reason as
model-only claims). Refresh `review_rules.toml` when Apple's guidelines page
changes date; keep ids stable so saved runs still resolve.

## Open items

1. Live App Store path verified 2026-11-27 (with Ollama `llama3.1:8b`); one real
   capture so far. Add more (an idea with paid competitors would help).
2. `afm` backend works (`fm respond --model system --no-stream --greedy`, checked
   2026-11-27) but over-claims: on a URL-checking idea it ticked camera, location,
   motion, files and always-running with no support in the text. Model-only
   (`(model)`) claims currently score in full.
3. Relevance is keyword overlap; consider matching on category and genre.
4. Charts, review mining and the App Store Connect outcome loop are not built
   (ADR 0001, "Not in v1").
