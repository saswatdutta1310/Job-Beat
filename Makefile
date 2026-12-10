.PHONY: dev-seed openapi test
dev-seed:        ## backend with fake fleet data on :8000 (frontend dev)
	cd server && JOBBEAT_SEED=1 uvicorn app.main:app --reload --port 8000

openapi:         ## regenerate docs/openapi.json after ANY change to models.py/routes
	cd server && python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2))" > ../docs/openapi.json

test:
	pytest server && cargo test --manifest-path agent/Cargo.toml
