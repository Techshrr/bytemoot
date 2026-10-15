.PHONY: spec-check infra-check dev-init dev-up dev-down dev-logs
spec-check:
	python3 scripts/check_spec.py
infra-check:
	python3 scripts/check_docker_structure.py
	bash -n scripts/*.sh deploy/*.sh
dev-init:
	bash scripts/init-local-secrets.sh
dev-up:
	bash scripts/preflight.sh
	docker compose -f compose.yaml -f compose.dev.yaml up -d --build
dev-down:
	docker compose -f compose.yaml -f compose.dev.yaml down
dev-logs:
	docker compose -f compose.yaml -f compose.dev.yaml logs -f web
