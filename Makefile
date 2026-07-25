.PHONY: install ingest ask triage eval test demo status audit serve-knowledge lint

PYTHON ?= python
export COPILOT_SIMULATE ?= 1
export COPILOT_MODE ?= read_only
export COPILOT_OFFLINE ?= 1

install:
	$(PYTHON) -m pip install -e .
	$(PYTHON) -m pip install -r requirements.txt

ingest:
	$(PYTHON) -m copilot.cli ingest

ask:
	$(PYTHON) -m copilot.cli ask "$(Q)"

triage:
	$(PYTHON) -m copilot.cli triage "$(Q)"

compare:
	$(PYTHON) -m copilot.cli compare "$(Q)"

eval:
	$(PYTHON) -m copilot.cli eval --min-hit-at-5 0.7

test:
	$(PYTHON) -m pytest -q

status:
	$(PYTHON) -m copilot.cli status

audit:
	$(PYTHON) -m copilot.cli audit --verify

serve-knowledge:
	$(PYTHON) -m copilot.mcp_servers.knowledge

demo:
	$(PYTHON) scripts/demo.py

lint:
	$(PYTHON) -m ruff check src tests || true
