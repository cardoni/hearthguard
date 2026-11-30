.PHONY: sync lint format typecheck test eval ci fetch-models migrate fly-deploy-backend fly-deploy-vision

UV ?= uv

sync:
	$(UV) sync --python 3.12

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

typecheck:
	$(UV) run mypy packages/core/src packages/ring_client/src apps/vision/src apps/backend/src eval scripts tests

test:
	$(UV) run pytest

eval:
	$(UV) run python -m eval.cli --out-dir eval/reports

ci: lint typecheck test eval

fetch-models:
	$(UV) run python scripts/fetch_models.py --out-dir models

migrate:
	$(UV) run alembic upgrade head

fly-deploy-backend:
	flyctl deploy . --remote-only --depot=false --ha=false --config infra/fly.backend.toml --dockerfile infra/Dockerfile.backend

fly-deploy-vision:
	flyctl deploy . --remote-only --depot=false --ha=false --config infra/fly.vision.toml --dockerfile infra/Dockerfile.vision
