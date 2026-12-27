.PHONY: setup app run restart stop test hands-check dev evals logs bench

APP := $(HOME)/Applications/Jarvis.app
PY := brain/.venv/bin/python

app:
	./scripts/build-app.sh release

setup: brain/.venv
	./scripts/setup-signing.sh

run: brain/.venv app restart

restart:
	-pkill -f "Jarvis.app/Contents/MacOS/Jarvis"
	@sleep 1
	open $(APP)

stop:
	-pkill -f "Jarvis.app/Contents/MacOS/Jarvis"

brain/.venv:
	cd brain && uv sync

test: brain/.venv
	cd brain && .venv/bin/python -m unittest discover -s tests -v

hands-check: brain/.venv
	cd brain && .venv/bin/jarvis-dev --hands-check

dev: brain/.venv
	cd brain && .venv/bin/jarvis-dev "$(T)" $(ARGS)

bench: brain/.venv
	cd brain && .venv/bin/python -m jarvis.bench $(ARGS)

evals: brain/.venv
	$(PY) evals/run.py $(F) -v

logs:
	tail -f "$(HOME)/Library/Application Support/Jarvis/logs/brain.log"
