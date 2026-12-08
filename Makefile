PYTHON ?= python3
export PYTHONPATH := src
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: test smoke semantic-smoke

test:
	$(PYTHON) -m unittest discover -s tests -p 'test_*.py'

smoke:
	$(PYTHON) scripts/smoke.py

semantic-smoke:
	@test -n "$(MODEL_DIR)" || (printf '%s\n' 'Set MODEL_DIR to your verified local model directory.'; exit 2)
	$(PYTHON) scripts/smoke.py --model-dir "$(MODEL_DIR)"
