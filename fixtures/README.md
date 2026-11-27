# Fixtures

## `scan_school_geofence_live.json` (REAL)

A live App Store capture taken with `--save-scan` on 2026-11-27 (country `us`,
platform `ios`, 6 queries, none failed, 124 distinct apps). The idea was typed
at the `ideascan.py -` prompt:

    An app that alerts parents when a kid's iPhone leaves the school geofence
    Parents would pay monthly.

The card came from Ollama `llama3.1:8b`, which chose the search phrases
`school monitoring, kid tracking, parental alert, geofence alert, child safety,
school safety`. The regression test replays the scan offline with `--no-llm`
and those phrases pinned via `--keywords`; that replay matched the live run on
every row, gate and the decision (Park, failed free-competitor gate on Securly
Home and BusRight). Since the core-job check (2026-11-27) only BusRight fails
the gate: its description mentions location, Securly Home's stored 600
characters do not, so Securly Home is now listed as topic-only.

Known noise worth keeping in view: keyword-overlap relevance (open item 3)
counts "School Safety OT Calculator" as a relevant competitor, and BusRight is
a school-bus tracker rather than a geofence app. The test pins today's
behaviour; when relevance improves, expect this case's numbers to move, and
update them deliberately.

The data is public App Store metadata as of the capture date; it will drift
from the live store, which is the point of keeping a frozen copy.

## `scan_sailboat_live.json` (REAL)

A live capture from 2026-11-27 (`us`, `ios`, 6 queries, 127 apps) for the idea

    I want to mount my iphone on the mast of my sailboat, and compenste for
    rolling , watchout for any nav lights and warn me via my iWatch of any ROW issues

with the search phrases inkling-2-mini chose: `sailing, boat navigation, nav
lights, right of way, sailboat, marine safety`. It is the case behind the
core-job check: five strong free boating apps (SailFlow, Savvy Navvy, Argo,
SeaDrive, YachtWorld) share the topic but none mentions a camera, motion or
the watch, so they must not fail the free-competitor gate.

## `scan_geofence.json` (SYNTHETIC)

Invented apps shaped like normalized App Store search results, built to
exercise every branch of the scorer. It says nothing about the real market.
It stays because it covers branches the real capture does not (paid
competitors, recent releases).
