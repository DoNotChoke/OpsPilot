# OpsPilot — standard commands (CLAUDE.md §3). Stays compatible with GNU make 3.81.
SHELL := /bin/bash
.DEFAULT_GOAL := help

PROFILE ?=
SVC ?=
SCENARIO ?=
SCENARIOS ?=
RUNS ?= 1

CLUSTER := opspilot
KUBE_CONTEXT := kind-$(CLUSTER)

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

cluster-up: ## Create the opspilot kind cluster (idempotent)
	uv run python scripts/preflight.py
	@if kind get clusters 2>/dev/null | grep -qx '$(CLUSTER)'; then \
		echo "cluster $(CLUSTER) already exists, only exporting kubeconfig"; \
		kind export kubeconfig --name $(CLUSTER); \
	else \
		kind create cluster --config infra/kind/cluster.yaml --wait 180s; \
	fi
	kubectl --context $(KUBE_CONTEXT) wait --for=condition=Ready nodes --all --timeout=180s

cluster-down: ## Delete the opspilot kind cluster (leaves other clusters alone)
	kind delete cluster --name $(CLUSTER)

status: ## Pods per namespace + requests.memory vs budget (default: enabled profile)
	uv run python scripts/status.py --context $(KUBE_CONTEXT) $(if $(PROFILE),--profile $(PROFILE))

up: ## Enable a profile via ArgoCD from the pushed branch (PROFILE=core|agent|data|ml)
	uv run python scripts/gitops.py up $(or $(PROFILE),core) --context $(KUBE_CONTEXT)

down: ## Disable a profile; included profiles stay up (PROFILE=...)
	uv run python scripts/gitops.py down $(or $(PROFILE),core) --context $(KUBE_CONTEXT)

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
