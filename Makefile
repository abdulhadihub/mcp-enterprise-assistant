.PHONY: install install-postgres migrate seed demo eval report process-log ask test lint server api clean

install:
	python -m pip install -e ".[dev]"

install-postgres:
	python -m pip install -e ".[postgres]"

migrate:
	python -m enterprise_assistant.cli migrate

seed:
	python -m enterprise_assistant.cli seed

demo:
	python -m enterprise_assistant.cli demo

eval:
	python -m enterprise_assistant.cli eval

report:
	python -m enterprise_assistant.cli report

process-log:
	python -m enterprise_assistant.cli process-log

ask:
	python -m enterprise_assistant.cli ask --user $(AS_USER) --request "$(REQUEST)"

test:
	pytest -q

lint:
	ruff check src tests

server:
	python -m enterprise_assistant.server

api:
	python -m enterprise_assistant.api

clean:
	rm -rf runs .pytest_cache .ruff_cache
