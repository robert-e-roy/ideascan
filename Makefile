# ideascan -- run and test. `make` alone lists targets.
PY ?= python3
ARGS ?=

.PHONY: help test card scan fixture-demo

help:
	@echo 'make test                          unit + CLI + regression tests (offline)'
	@echo 'make card IDEA="..."               print the card the model (or heuristic) builds, no scan'
	@echo 'make scan IDEA="..."               full run: card, live App Store scan, rows, decision'
	@echo '        add NOLLM=1 to skip the model, KW="a b, c d" to set the search phrases,'
	@echo '        ARGS="--ask --ledger ledger.jsonl --tsv" for extras'
	@echo 'make fixture-demo                  the synthetic geofence fixture, no network, no model'

test:
	$(PY) -m unittest discover -s tests -v

NOLLM_FLAG = $(if $(NOLLM),--no-llm)
KW_FLAG = $(if $(KW),--keywords "$(KW)")

card:
	$(PY) ideascan.py --card-only $(NOLLM_FLAG) $(KW_FLAG) $(ARGS) "$(IDEA)"

scan:
	$(PY) ideascan.py $(NOLLM_FLAG) $(KW_FLAG) $(ARGS) "$(IDEA)"

fixture-demo:
	$(PY) ideascan.py --no-llm --keywords "geofence alert, geofence" --scan-json fixtures/scan_geofence.json \
		--as-of 2026-11-27 --tsv "I want an app that tells me when someone leaves a geofence"
