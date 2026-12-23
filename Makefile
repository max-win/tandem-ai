# Tandem: one-word entry points. Everything stays inside this folder (.venv, app/build).
PY := .venv/bin/python
CLI := $(PY) -m lookout.cli

.PHONY: app app-debug brain-only open brain doctor test test-python test-swift clean help

help:
	@echo "make app         Python brain + Tandem.app in one go (scripts/install.sh)"
	@echo "make app-debug   same, with a faster debug build of the app"
	@echo "make open        open app/build/Tandem.app"
	@echo "make doctor      check that the models in your settings answer"
	@echo "make brain       run the brain on ws://127.0.0.1:8765 (the app starts one by itself)"
	@echo "make test        Python tests and Swift tests"
	@echo "make clean       remove .venv and build output"

app:
	scripts/install.sh

app-debug:
	scripts/install.sh --debug

brain-only:
	scripts/install.sh --brain

open:
	open app/build/Tandem.app

$(PY):
	scripts/install.sh --brain

brain: $(PY)
	$(CLI) serve --provider studio:qwen4-35b-a3b

doctor: $(PY)
	$(CLI) doctor

test: test-python test-swift

test-python: $(PY)
	$(PY) -m pip install --quiet --disable-pip-version-check -e '.[dev]' 2>/dev/null || uv pip install --quiet --python $(PY) -e '.[dev]'
	$(PY) -m pytest -p no:cacheprovider

test-swift:
	app/scripts/test.sh

clean:
	rm -rf .venv app/build app/.build
