# Neo4j Graph Visualizer - developer entrypoints.
# Windows PowerShell users can run the same commands directly (README.md lists them);
# `make` works on Linux, macOS, WSL and Git-Bash when make is installed.

IMAGE      ?= neo4j-visualizer:0.1.0
PY         ?= python
STREAMLIT  ?= python -m streamlit
COMPOSE    ?= docker compose
KUBECTL    ?= kubectl
K8S_LOCAL  ?= k8s/overlays/local
K8S_PROD   ?= k8s/overlays/production

.DEFAULT_GOAL := help
.PHONY: help install dev run smoke seed seed-clean assets lint fmt test check \
        docker-build docker-up docker-neo4j docker-smoke docker-seed docker-logs \
        docker-down docker-clean k8s-apply-local k8s-apply-prod k8s-status \
        k8s-port-forward k8s-delete k8s-build clean

help: ## Show this help
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

install: ## Install runtime + dev dependencies
	$(PY) -m pip install -r requirements.txt -r requirements-dev.txt

run: ## Run the app locally (streamlit on http://127.0.0.1:8501)
	$(STREAMLIT) run app/main.py

dev: run ## Alias for run

smoke: ## Connection check against the configured Neo4j
	$(PY) scripts/smoke_connect.py --schema

seed: ## Seed the demo graph (writes to the database; uses a scratch DB)
	$(PY) scripts/seed_demo_graph.py --yes

seed-clean: ## Remove the demo nodes created by `make seed`
	$(PY) scripts/seed_demo_graph.py --yes --clean

assets: ## Vendor vis-network locally for offline rendering
	$(PY) scripts/fetch_vis_assets.py

lint: ## Ruff lint + format check
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

fmt: ## Apply ruff formatting
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

test: ## Run the offline test suite (no Neo4j, no network)
	$(PY) -m pytest

check: lint test ## Lint then test

docker-build: ## Build the container image
	$(COMPOSE) build

docker-up: ## Start the app container only (uses an existing Neo4j)
	$(COMPOSE) up -d app

docker-neo4j: ## Start app + Neo4j 5 + demo seed
	$(COMPOSE) --profile neo4j up -d

docker-seed: ## Re-run the demo seed against the compose Neo4j
	$(COMPOSE) --profile neo4j run --rm seed

docker-smoke: ## Connection check from inside the container network
	$(COMPOSE) --profile tools run --rm smoke

docker-logs: ## Tail app logs
	$(COMPOSE) logs -f app

docker-down: ## Stop containers (keeps the Neo4j volume)
	$(COMPOSE) --profile neo4j --profile tools down

docker-clean: ## Stop containers and delete the Neo4j volume
	$(COMPOSE) --profile neo4j --profile tools down -v

k8s-build: docker-build ## Build and load the image into a local kind cluster
	kind load docker-image $(IMAGE) --name $(or $(KIND_CLUSTER),kind)

k8s-apply-local: ## Apply the local overlay (kind / minikube / k3d)
	$(KUBECTL) apply -k $(K8S_LOCAL)

k8s-apply-prod: ## Apply the production overlay
	$(KUBECTL) apply -k $(K8S_PROD)

k8s-status: ## Pods, service, probes
	$(KUBECTL) get pods,svc,ingress -n neo4j-visualizer
	$(KUBECTL) describe pod -n neo4j-visualizer -l app.kubernetes.io/name=neo4j-visualizer | head -n 40

k8s-port-forward: ## Expose the service at http://127.0.0.1:8501
	$(KUBECTL) port-forward -n neo4j-visualizer svc/neo4j-visualizer 8501:8501

k8s-delete: ## Remove the namespace objects created by the overlays
	$(KUBECTL) delete -k $(K8S_LOCAL) --ignore-not-found
	$(KUBECTL) delete -k $(K8S_PROD) --ignore-not-found

clean: ## Remove caches and build artefacts
	rm -rf .pytest_cache .ruff_cache __pycache__ app/__pycache__ app/**/__pycache__
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
