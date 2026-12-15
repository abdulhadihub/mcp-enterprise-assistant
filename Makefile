.PHONY: install demo eval report process-log test server clean

install:
	python -m pip install -e ".[dev]"

demo:
	python -m enterprise_assistant.cli demo

eval:
	python -m enterprise_assistant.cli eval

report:
	python -m enterprise_assistant.cli report

process-log:
	python -m enterprise_assistant.cli process-log

test:
	pytest -q

server:
	python -m enterprise_assistant.server

clean:
	rm -rf runs .pytest_cache
