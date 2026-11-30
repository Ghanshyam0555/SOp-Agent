.PHONY: install run test eval docker zip

PROVIDER ?= anthropic

install:
	python3.12 -m venv .venv
	.venv/bin/pip install -r requirements-dev.txt

run:
	.venv/bin/uvicorn server.main:app --host 0.0.0.0 --port 8000 --workers 1

test:
	.venv/bin/python -m pytest -q

eval:
	SOP_TODAY=2026-10-15 .venv/bin/python -m evals.run_evals --provider $(PROVIDER)

docker:
	docker build -t sop-agent .

zip:
	git archive --format=zip HEAD -o submission.zip
