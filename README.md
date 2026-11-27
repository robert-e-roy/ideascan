# ideascan

Turn a rough app idea into a researched, scored decision. It implements the
"App Idea Scoring Rubric" sheet: three gates, eight weighted rows, and the
Build / Prototype / Park bands.

    python3 ideascan.py "I want an app that tells me when someone leaves a geofence"

Python 3.11+, standard library only.

## What happens

1. **Card.** A model turns the idea into search keywords, capabilities and
   sensitive topics. The idea text is ground truth: vocabulary matches in it are
   always kept; the model can add, never remove. No model, or a failed one: a
   keyword heuristic builds the card. `--keywords "a b, c d"` overrides both.
2. **Scan.** Each keyword goes to the public iTunes Search API (about 20 calls a
   minute: calls are spaced 3.2 s apart and cached for 24 h). A rate-limited scan
   keeps what it has and says so.
3. **Rows.** Code fills what the data can answer:

   | Row or gate | Source |
   |---|---|
   | Open space, Pricing fit, Free-competitor gate | `auto`: from the scan |
   | Sensor, Privacy, Chat-test gate | `suggested`: from the idea text, confirm them |
   | Repeat use, Typical-user fit, Build risk, Your leverage, Evidence gate | yours: `--score`, `--gate`, `--audience`, or `--ask` |

4. **Decision.** A failed gate parks the idea. Open rows give a range, and the
   decision is named anyway when no value of them could change it.

## Running it

    python3 ideascan.py --card-only "..."          # check the parse first, no scan
    python3 ideascan.py --ask "..."                # prompts for the rows only you can score
    python3 ideascan.py --ask -                    # type the idea at a prompt; a blank line (or Ctrl-D) finishes
    python3 ideascan.py --platform ios,mac "..."   # search the iPhone and Mac stores together (also ipad)
    python3 ideascan.py --no-llm --keywords "geofence alert, family locator" "..."
    python3 ideascan.py "..." --score repeat_use=3:weekly --score leverage=2:iOS+location --audience "parents, on forums" --tsv --ledger ledger.jsonl
    make test                                      # offline; no network, no model
    make fixture-demo                              # the synthetic fixture end to end

`--save-scan f.json` keeps a scan; `--scan-json f.json` scores it again without
the network, so you can tune `config.toml` against a real capture.
`--tsv` prints columns D:O of the Ideas sheet (paste after typing the name in A).
`--ledger` appends one JSON line per run; the later App Store Connect loop reads it.

With more than one store, each search runs once per store (twice the calls, so
about twice the time at Apple's rate limit). An app in both stores (a universal
purchase) is counted once and tagged `[ios+mac]`; the report adds a
"relevant by store" line. The Mac search also returns iPhone apps that run on
Apple-silicon Macs, since they compete there too. Set a default with
`platform = "ios,mac"` under `[scan]` in `config.toml`.

On a Mac-only scan (`--platform mac`) the "Sensor or context need" row becomes
**Desktop context need**: watching files and folders, running from the menu
bar, automating or working across other apps, handling files in bulk
(`[vocab.desktop]` in `config.toml`). It keeps the same weight and sheet
column, so the max (48) and the Build/Prototype bands are unchanged and Mac
scores compare directly with iOS ones. The Chat test counts these desktop
needs whenever the Mac store is in the scan. A mixed `ios,mac` scan keeps the
iPhone sensor row.

Progress (each stage, each model backend tried, each App Store search with
its app count) goes to stderr, so stdout stays just the report; `--quiet`
turns it off. A piped idea (`cat idea.txt | ideascan.py -`) is read whole and
cannot be combined with `--ask`; one typed at the prompt can.

Exit codes: `2` config or input error, `3` the scan returned nothing usable, `130` cancelled at the prompt.

The Chat test also passes when the idea reads **off-page data**: something a
chat assistant given the same text or link would not see or check, such as
hidden schema.org markup, the employer's own careers site, WHOIS or domain age,
or a cross-check against registries (`[vocab] offpage`). Like stored data it is
taken from your own words only. It shows on the card as `off-page data:`.

## App Review check

The report ends with an **APP REVIEW** section. It lists the App Store Review
Guideline rules the idea may run into, from a short list of about 40
idea-level rules in `review_rules.toml`. Each rule has Apple's own wording,
and is marked `NEVER` (not allowed for an ordinary developer) or
`ALLOWED IF` (with its condition). The model picks the rules in the same call
that writes the card, so there is no extra wait. Unknown rule ids are
dropped.

A few rules also have a **backstop**: they are listed whenever your own text
names what triggers them, even if the model misses them. Camera or microphone
brings up 2.5.14 (recording needs consent and an indicator), background work
2.5.4, location 5.1.5, children 5.1.4, and health 5.1.3. Each listed rule says
whether it came from "your text" or from the "model". The triggers live in
`review_rules.toml` and must use names from `[vocab]`.

These are a reading of the idea, not a review, so they **never change the
score or the decision**. A `NEVER` that is really right would block release, so read it
and park the idea yourself (`gate …` at the `refine>` prompt) if it applies.
With `--no-llm` only the backstop runs, and the section says so.

The list records the guidelines date it was made from (currently
2026-10-16). When Apple updates the guidelines, refetch the page and update
`review_rules.toml`, keeping the ids stable. Remove `[review] rules_file`
from `config.toml` to turn the check off.

## Saving, rerunning and refining

Every run is saved as a run file: the full result plus the inputs (the idea,
your refinements, options, your scores and gates, the as-of date). By default
it goes to `~/.ideascan/runs/` (`[runs] dir`), which is outside this repo on
purpose because run files hold unreleased ideas. `--json FILE` picks the file
and `--no-save` skips saving.

At a terminal, the report is followed by a `refine>` prompt:

    any text                  add a feature or correction to the idea
    score KEY=N[:why]         set a row, e.g. score repeat_use=3:every passage
    gate KEY=pass|fail[:why]  set a gate
    keywords a, b, c          replace the search phrases
    platform ios,mac          change the store(s)
    remodel                   ask the model for a fresh card (slow)
    report                    print the full report again

A blank line finishes. Each change is rescored in seconds. The saved model card
is re-merged with the new text, so there is no model call, and only new search
phrases go to the App Store. "What changed" then lists the card, gate, row and
decision changes, and the run file is saved again. Refinements are added to the
idea text itself, so a refinement such as "it uses the gyro" counts as evidence
from your own words.

Later:

    python3 ideascan.py --resume ~/.ideascan/runs/2026-11-27-i-want-to-mount-my-iphone.json
    python3 ideascan.py --resume RUN.json --refine "it also logs every encounter" --score leverage=2:sailor

A resumed run keeps its saved as-of date unless you pass `--as-of`. There is no
prompt when stdin is not a terminal (pipes, `!` in Claude Code), so
`--refine` / `--score` are the scripted way in. A run file from a newer
ideascan is refused.

## Models

`[models] order` is a fallback chain; the first backend that returns a JSON
object wins, and each failure is reported.

| kind | works with |
|---|---|
| `ollama` | a local or remote Ollama (default `inkling-2-mini:latest`; `--model` picks another) |
| `openai` | any OpenAI-compatible server: LM Studio, llama.cpp, `mlx_lm.server`, vLLM |
| `anthropic` | the Anthropic API, key read from the Keychain |
| `command` | any program that prints one JSON object, e.g. Apple Foundation Models via `fm` |

Credentials live in the Keychain only (`security add-generic-password -s NAME -a "$USER" -w`).
The `afm` backend's `argv` in `config.toml` is a **placeholder**: run `fm --help`,
fix it, then put `"afm"` first in `order`.

Anything only the model claims (a sensor, desktop need, sensitive topic, or
background/stored-data need the idea text does not mention) shows on the card
as `(model)` but scores nothing and cannot pass the Chat test; confirm it with
`--score` / `--gate` if it is real. `[models] model_claims_score = true` turns
that off. In a 2026-11-27 comparison on the same idea, `inkling-2-mini` gave
the most faithful card; `llama3.1:8b` was close; AFM (`--backend afm`, about
12 s) ticked nearly every capability and chose one-word search phrases, so it
is not yet a good card writer.

## Limits worth knowing

- The live App Store path has **not been run against the real API** from the
  development sandbox (its network was blocked); the code is tested against
  response shapes and a synthetic fixture (`fixtures/README.md`). Run
  `--save-scan` once on your Mac and check the competitors list by eye.
- The search API does not show in-app purchases: a free app with a subscription
  looks free, and the pricing row says so.
- Relevance is keyword overlap (`[scan] match`). Bad keywords give a wrong
  competitor list, which is why the card and the competitor list are printed.
- Weights and thresholds mirror the sheet. Change `config.toml` and the sheet together.

## License

MIT. See `LICENSE`.
