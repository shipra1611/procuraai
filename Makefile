.PHONY: up down test data eval
up:
	docker compose up --build -d
down:
	docker compose down
test:
	cd backend && python -m pytest -q
data:
	cd backend && python -m scripts.generate_synthetic --n 500 --out ../data/synthetic_pos.jsonl
eval:
	cd backend && python -m scripts.eval_rules --data ../data/synthetic_pos.jsonl
