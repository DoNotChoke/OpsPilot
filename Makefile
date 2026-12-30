# OpsPilot — standard commands (CLAUDE.md §3). Stays compatible with GNU make 3.81.
SHELL := /bin/bash
.DEFAULT_GOAL := help

PROFILE ?=
SVC ?=
SCENARIO ?=
DURATION ?= 10m
SCENARIOS ?=
RUNS ?= 1
RESUME ?=
MINUTES ?=
CALLS ?= 1
SIZE ?= small
DAYS ?= 1
FIRST ?=
JOB ?=
DAY ?=

CLUSTER := opspilot
KUBE_CONTEXT := kind-$(CLUSTER)

.PHONY: help hooks check-arm64 fmt lint typecheck test test-int \
	cluster-up cluster-down up down status build llm-smoke kafka-smoke chaos chaos-stop truth-sync alert-sync labels generate spark reconcile eval port-forward grafana-password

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

lint: ## ruff format --check + ruff check + shellcheck
	uv run ruff format --check .
	uv run ruff check .
	shellcheck $$(git ls-files '*.sh')

typecheck: ## mypy --strict
	uv run mypy .

test: ## Unit tests (skips integration)
	uv run pytest

test-int: ## Integration tests against real backends on kind
	uv run pytest -m integration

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

up: ## Enable a profile via ArgoCD from the pushed branch (PROFILE=core|agent|data|data-stream|data-batch|ml)
	uv run python -m scripts.gitops up $(or $(PROFILE),core) --context $(KUBE_CONTEXT)

down: ## Disable a profile; included profiles stay up (PROFILE=...)
	uv run python -m scripts.gitops down $(or $(PROFILE),core) --context $(KUBE_CONTEXT)

port-forward: ## Grafana :3000, Prometheus :9090, Alertmanager :9093 (Ctrl-C to stop)
	@echo "Grafana       http://localhost:3000  (user admin, password: make grafana-password)"
	@echo "Prometheus    http://localhost:9090"
	@echo "Alertmanager  http://localhost:9093"
	@trap 'kill $$(jobs -p) 2>/dev/null' EXIT; trap 'exit 0' INT TERM; \
	kubectl --context $(KUBE_CONTEXT) -n observability port-forward svc/grafana 3000:80 & \
	kubectl --context $(KUBE_CONTEXT) -n observability port-forward svc/kps-prometheus 9090:9090 & \
	kubectl --context $(KUBE_CONTEXT) -n observability port-forward svc/kps-alertmanager 9093:9093 & \
	wait

grafana-password: ## Print the generated Grafana admin password
	@kubectl --context $(KUBE_CONTEXT) -n observability get secret grafana-admin \
		-o go-template='{{index .data "admin-password" | base64decode}}{{"\n"}}'

llm-smoke: ## Check the vLLM endpoint: chat + tool call (CALLS=10)
	uv run python -m llm.smoke --calls $(CALLS)

build: ## Build a service, or the Spark jobs (SVC=spark), for arm64 + amd64 and load it into kind (SVC=<name>)
	uv run python scripts/build.py $(SVC) --cluster $(CLUSTER)

kafka-smoke: ## Write one message per Kafka topic and read it back
	uv run python -m scripts.kafka_smoke

chaos: ## Inject one fault, wait, clean up, record truth (SCENARIO=S01 DURATION=10m)
	@test -n "$(SCENARIO)" || { echo "usage: make chaos SCENARIO=S01 [DURATION=10m]"; exit 2; }
	uv run python target/injector.py inject $(SCENARIO) --duration $(DURATION)

chaos-stop: ## Remove the active fault, for example after a crash
	uv run python target/injector.py stop

truth-sync: ## Copy finished truth records to the lakehouse (profile data; can be repeated)
	uv run python -m target.truth_sync

alert-sync: ## Keep the alerts of alert-bridge in a file (profile agent) and copy them to the lakehouse (profile data)
	uv run python -m lakehouse.alert_sync

labels: ## Say for each suspect of an incident whether it was broken (profile data, after JOB=features)
	uv run python -m lakehouse.labels

generate: ## Make days of synthetic history and their truth, then compare (DAYS=90 FIRST=2026-09-21)
	uv run python -m generator run --size $(SIZE) --days $(DAYS) $(if $(FIRST),--first $(FIRST))
	uv run python -m generator truth --days $(DAYS) $(if $(FIRST),--first $(FIRST))
	uv run python -m generator check --size $(SIZE) --days $(DAYS) $(if $(FIRST),--first $(FIRST))

spark: ## Run Spark jobs on the cluster, one after the other (JOB="bronze silver gold features" or raw_shop, DAY=2026-09-21 DAYS=1)
	@test -n "$(JOB)" -a -n "$(DAY)" || { echo 'usage: make spark JOB="bronze silver gold" DAY=2026-09-21 [DAYS=3]'; exit 2; }
	uv run python scripts/build.py spark --missing --cluster $(CLUSTER)
	uv run python -m lakehouse.submit $(JOB) --day $(DAY) --days $(DAYS)

reconcile: ## Compare Flink with Spark, minute by minute (DAY=2026-12-28, profile data-stream)
	@test -n "$(DAY)" || { echo 'usage: make reconcile DAY=2026-12-28'; exit 2; }
	uv run python scripts/build.py spark --missing --cluster $(CLUSTER)
	uv run python -m lakehouse.reconcile $(DAY)

eval: ## Run the eval harness (SCENARIOS=S01..S10 RUNS=2, or RESUME=<ts>; MINUTES=100)
	uv run python -m evals --scenarios "$(SCENARIOS)" --runs $(RUNS) \
		$(if $(RESUME),--resume $(RESUME)) $(if $(MINUTES),--minutes $(MINUTES))
