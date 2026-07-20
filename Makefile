.PHONY: install lint test run migrate up down logs backup

install:
	python -m pip install -e '.[dev]'

lint:
	ruff check .
	ruff format --check .
	mypy src

test:
	pytest -q

run:
	uvicorn velmora_bot.app:app --reload --port 8080

migrate:
	alembic upgrade head

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f bot

backup:
	./scripts/backup.sh
