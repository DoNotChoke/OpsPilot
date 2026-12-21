# OpsPilot — standard commands (CLAUDE.md §3). Stays compatible with GNU make 3.81.
SHELL := /bin/bash
.DEFAULT_GOAL := help

PROFILE ?= core
SVC ?=
SCENARIO ?=
SCENARIOS ?=
RUNS ?= 1

todo = @echo "TODO: $(1) not implemented yet (task $(2))"

.PHONY: help hooks check-arm64 fmt lint typecheck test test-int \
	cluster-up cluster-down up down status build llm-smoke chaos eval port-forward

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*## "}; {printf "%-14s %s\n", $$1, $$2}'

hooks: ## Install the pre-commit hook into .git/hooks
	uv run pre-commit install

check-arm64: ## Check whether images in scripts/arm64-images.txt have linux/arm64
	uv run python scripts/check_arm64.py

fmt: ## Auto-format code with ruff
	uv run ruff format .
	uv run ruff check --fix .

lint: ## ruff format --check + ruff check
	uv run ruff format --check .
	uv run ruff check .

typecheck: ## mypy --strict
	uv run mypy .

test: ## Unit tests (skips integration)
	uv run pytest

test-int: ## Integration tests against real backends on kind
	$(call todo,test-int,P1-04)

cluster-up: ## Create the opspilot kind cluster
	$(call todo,cluster-up,P0-03)

cluster-down: ## Delete the opspilot kind cluster
	$(call todo,cluster-down,P0-03)

status: ## Pods per namespace + requests.memory vs budget
	$(call todo,status,P0-03)

up: ## Enable a profile via ArgoCD (PROFILE=core|agent|data|ml)
	$(call todo,up PROFILE=$(PROFILE),P0-04)

down: ## Disable a profile (PROFILE=...)
	$(call todo,down PROFILE=$(PROFILE),P0-04)

port-forward: ## Grafana, kagent UI, Langfuse, ArgoCD
	$(call todo,port-forward,P0-05)

llm-smoke: ## Check the vLLM endpoint: chat + tool call
	$(call todo,llm-smoke,P1-01)

build: ## buildx multi-arch, then load into kind (SVC=<name>)
	$(call todo,build SVC=$(SVC),P1-04)

chaos: ## Inject one scenario (SCENARIO=S01)
	$(call todo,chaos SCENARIO=$(SCENARIO),P1-08)

eval: ## Run the eval harness (SCENARIOS=S01,S02 RUNS=3)
	$(call todo,eval SCENARIOS=$(SCENARIOS) RUNS=$(RUNS),P1-10)
