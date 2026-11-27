# 0001: Plain-language front door, deterministic scan and scoring

Status: accepted (2026-11-27)

## Context

The idea-scoring rubric (a sheet with three gates and eight weighted rows) is
slow to fill by hand, and four of its rows can be answered from public App
Store data. A general chat assistant could score an idea from text alone, but it
cannot run a live scan, keep a history, or show the evidence behind a number.

## Decision

1. The user states the idea in plain language. A model turns it into a **card**
   (job, search keywords, capabilities, sensitive topics). The model proposes;
   vocabulary matches in the idea text are ground truth and can only be added to.
2. Everything after the card is code: the App Store scan, relevance filtering,
   row scores, gates, bands and the decision. Same input, same output; the model
   is never in the scoring path.
3. Only rows the data can answer are automatic (open space, pricing fit, the
   free-competitor gate). Sensor and privacy are *suggested* from the idea text.
   Repeat use, typical-user fit, build risk, leverage and the evidence gate are
   the user's, because they are the author's blind spots or private knowledge.
4. Unknown stays unknown: a row with no evidence is `None`, not 0. The decision
   reports a range and names the outcome when no value of the open rows could
   change it.
5. Model backends are pluggable and ordered (`ollama`, OpenAI-compatible,
   Anthropic, external command), so Apple Foundation Models can lead and any
   other model can follow. Credentials come from the Keychain only.

## Consequences

- The tool works with no model at all (`--no-llm`, keywords by flag).
- Live scans are limited by Apple's roughly 20 calls a minute; calls are spaced
  and cached, and a rate-limited scan keeps what it has and says so.
- The iTunes Search API does not expose in-app purchases, so a free app with a
  subscription looks free. The pricing row says so in its reason.
- Weights, thresholds and vocabularies live in `config.toml` and mirror the
  sheet; change both together.

## Not in v1

Top-chart positions (Apple's marketing-tools feed lists ids and names only and
would need a lookup per app), review mining, App Store Connect outcome tracking
(the ledger file exists so it can be added), a Swift port.
