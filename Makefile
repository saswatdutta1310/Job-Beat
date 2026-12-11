.PHONY: dev-seed dev-mtls e2e openapi test
dev-seed:        ## backend with fake fleet data on :8000 (frontend dev)
	cd server && JOBBEAT_SEED=1 uvicorn app.main:app --reload --port 8000

dev-mtls:        ## server requiring agent client certs (run scripts/gen-certs.sh first)
	cd server && uvicorn app.main:app --port 8000 \
		--ssl-certfile ../certs/server.crt --ssl-keyfile ../certs/server.key \
		--ssl-cert-reqs 2 --ssl-ca-certs ../certs/ca.crt

e2e:            ## full agent->server loop against an empty server (scripts/e2e.sh)
	bash scripts/e2e.sh

openapi:         ## regenerate docs/openapi.json after ANY change to models.py/routes
	cd server && python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2))" > ../docs/openapi.json

test:
	pytest server && cargo test --manifest-path agent/Cargo.toml
