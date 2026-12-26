.PHONY: setup check browser run package
PYTHON ?= .venv/bin/python

setup:
	python3 -m venv .venv
	$(PYTHON) -m pip install -r requirements-dev.txt

check:
	$(PYTHON) -m pytest -q
	node --check static/app.js
	node --check static/research.js
	node --check static/workspace.js
	node --check static/ui-shell.js
	node --check static/disclosure.js
	node --check static/engine-v2.js
	node --check static/tasks.js
	node --check static/bai-theme.js
	node --test tests/test_history_races.mjs tests/test_workspace_races.mjs tests/test_disclosure.mjs tests/test_bai_theme.mjs

browser:
	$(PYTHON) -m playwright install chromium
	$(PYTHON) -m pytest -q -m browser

run:
	$(PYTHON) -m uvicorn app:app --host 127.0.0.1 --port 8091 --workers 1

package:
	$(PYTHON) scripts/package_release.py --output output/releases
