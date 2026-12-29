PYTHON ?= python3
NODE ?= node
HERDR_APP ?= herdr-app
MOD_DIR := mods/hitchmesh-handoff
REPO_ROOT := $(CURDIR)
DRY_RUN ?= 0

.PHONY: help check test

help:
	@echo "Usage: make <target> [DRY_RUN=1]"
	@echo "Targets:"
	@echo "  check   Syntax-check Python, shell, and Herdr mod files"
	@echo "  test    Run Python unittest suite and Herdr mod Node tests"

check:
	@echo "=== Checking Python ==="
	@$(PYTHON) -m compileall -q hitchmesh tests
	@echo "=== Checking shell scripts ==="
	@for f in hitchmesh/adapters/*/hook.sh hitchmesh/ops/*.sh; do \
		[ -e "$$f" ] || continue; \
		sh -n "$$f" || exit 1; \
	done
	@if command -v shellcheck >/dev/null 2>&1; then \
		for f in hitchmesh/adapters/*/hook.sh hitchmesh/ops/*.sh; do \
			[ -e "$$f" ] || continue; \
			shellcheck "$$f" || exit 1; \
		done; \
	fi
	@echo "=== Checking $(MOD_DIR) ==="
	@for f in "$(MOD_DIR)"/*.js "$(MOD_DIR)"/*.mjs; do \
		[ -e "$$f" ] || continue; \
		$(NODE) --check "$$f" || exit 1; \
	done
	@if command -v $(HERDR_APP) >/dev/null 2>&1; then \
		$(HERDR_APP) check "$(REPO_ROOT)/$(MOD_DIR)" || exit 1; \
	else \
		echo "[SKIP] $(HERDR_APP) not found in PATH; skipped runtime check"; \
	fi

test:
	@echo "=== Running Python tests ==="
	@$(PYTHON) -m unittest discover -s tests -t .
	@echo "=== Running Node tests ==="
	@$(NODE) --test "$(MOD_DIR)/parser.test.mjs"
