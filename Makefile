PYTHON ?= python3
UV ?= uv
NODE ?= node
HERDR_APP ?= herdr-app
MOD_DIR := mods/hitchmesh-handoff
REPO_ROOT := $(CURDIR)
DRY_RUN ?= 0
COMPONENT ?=
DRY_RUN_FLAG := $(if $(filter 1 true yes,$(DRY_RUN)),--dry-run,)

.PHONY: help check test coverage install uninstall doctor

help:
	@echo "Usage: make <target> [COMPONENT=cli|hooks|mods|skills] [DRY_RUN=1]"
	@echo "Targets:"
	@echo "  check      Syntax-check Python, shell, and Herdr mod files"
	@echo "  test       Run Python pytest suite and Herdr mod Node tests"
	@echo "  coverage   Run Python pytest suite with line/branch coverage report"
	@echo "  install    Install HitchMesh components via ./bin/hm install"
	@echo "  uninstall  Uninstall HitchMesh components via ./bin/hm uninstall"
	@echo "  doctor     Run read-only diagnostics via ./bin/hm doctor"

check:
	@echo "=== Checking Python ==="
	@$(PYTHON) -m compileall -q hitchmesh tests
	@echo "=== Checking shell scripts ==="
	@for f in hitchmesh/adapters/*/hook.sh; do \
		[ -e "$$f" ] || continue; \
		sh -n "$$f" || exit 1; \
	done
	@if command -v shellcheck >/dev/null 2>&1; then \
		for f in hitchmesh/adapters/*/hook.sh; do \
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
	@echo "=== Checking legacy contract name whitelist ==="
	@$(PYTHON) -c 'import pathlib, re, sys; pat = re.compile(r"hc-subagent|hc\.task|hc\.role|hc\.parent|hc\.worker|hc\.round|(?<![A-Za-z0-9_-])\.?hc-runs\b|\.hc-run\b|subagent-handoff|hc-session|hc-run-bundle|hc-case-store|hc_subagent|hc_run_bundle|hc_case_store|hc-cases|HC_SUBAGENT|HC_CASE_STORE|HC_CASES_|HC_SESSION_|HC_CALLER_CLI|HC_DEFAULT_CLI"); allow = {pathlib.Path("hitchmesh/compat.py"), pathlib.Path("hitchmesh/ops/migrate.py"), pathlib.Path("hitchmesh/ops/doctor.py"), pathlib.Path("mods/hitchmesh-handoff/parser.js")}; exts = {".py", ".sh", ".ts", ".js", ".mjs", ".json", ".md", ""}; roots = (pathlib.Path("hitchmesh"), pathlib.Path("mods/hitchmesh-handoff"), pathlib.Path("skills/hitchmesh"), pathlib.Path("bin/hm")); files = [p for r in roots for p in ([r] if r.is_file() else sorted(r.rglob("*"))) if p.is_file() and (p.suffix in exts) and "__pycache__" not in p.parts and "fixtures" not in p.parts and p not in allow and p.name not in ("parser.test.mjs", "README.md")]; hits = [f"{p}:{i}: {line.strip()}" for p in files for i, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1) if pat.search(line)]; (print("Legacy contract names found outside whitelist:\n" + "\n".join(hits), file=sys.stderr), sys.exit(1)) if hits else print("Legacy contract whitelist scan passed (0 non-whitelisted hits).")'

test:
	@echo "=== Running Python tests ==="
	@$(UV) run pytest
	@echo "=== Running Node tests ==="
	@$(NODE) --test "$(MOD_DIR)/parser.test.mjs"

coverage:
	@echo "=== Running Python tests with coverage ==="
	@$(UV) run pytest --cov --cov-report=term-missing:skip-covered

install:
	@./bin/hm install $(COMPONENT) $(DRY_RUN_FLAG)

uninstall:
	@./bin/hm uninstall $(COMPONENT) $(DRY_RUN_FLAG)

doctor:
	@./bin/hm doctor
