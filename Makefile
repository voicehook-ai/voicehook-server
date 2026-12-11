.PHONY: dev test lint fmt clean

dev:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip wheel
	.venv/bin/pip install -e ".[dev]"

test:
	.venv/bin/pytest -q
	.venv/bin/ruff check .

lint:
	.venv/bin/ruff check .

fmt:
	.venv/bin/ruff format .

clean:
	rm -rf .venv .pytest_cache .ruff_cache *.egg-info build dist
	find . -type d -name __pycache__ -exec rm -rf {} +
