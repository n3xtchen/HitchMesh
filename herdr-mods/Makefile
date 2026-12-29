NODE ?= node
HERDR_APP ?= herdr-app
HERDR_APP_HOME ?= $(HOME)/.config/herdr-app
MODS_DEST := $(HERDR_APP_HOME)/mods
MOD_DIRS := subagent-handoff
REPO_MODS_DIR := $(CURDIR)
DRY_RUN ?= 0

.PHONY: help check test install uninstall

help:
	@echo "Usage: make -C herdr-mods <target> [HERDR_APP_HOME=...] [DRY_RUN=1]"
	@echo "Targets:"
	@echo "  check      Syntax-check JS files and run herdr-app check when installed"
	@echo "  test       Run Node unit tests (*.test.mjs) for each mod"
	@echo "  install    Symlink mods into $(MODS_DEST) (protects non-symlink dirs)"
	@echo "  uninstall  Remove symlinks from $(MODS_DEST) that point into this repo"

check:
	@for d in $(MOD_DIRS); do \
		echo "=== Checking $$d ==="; \
		for f in "$$d"/*.js "$$d"/*.mjs; do \
			[ -e "$$f" ] || continue; \
			$(NODE) --check "$$f" || exit 1; \
		done; \
		if command -v $(HERDR_APP) >/dev/null 2>&1; then \
			$(HERDR_APP) check "$(REPO_MODS_DIR)/$$d" || exit 1; \
		else \
			echo "[SKIP] $(HERDR_APP) not found in PATH; skipped runtime check for $$d"; \
		fi; \
	done

test:
	@for d in $(MOD_DIRS); do \
		tests=$$(find "$$d" -maxdepth 1 -name '*.test.mjs' | sort); \
		if [ -z "$$tests" ]; then \
			echo "[SKIP] $$d: no *.test.mjs files"; \
			continue; \
		fi; \
		echo "=== Testing $$d ==="; \
		$(NODE) --test $$tests || exit 1; \
	done

install:
	@if [ "$(DRY_RUN)" != "1" ]; then mkdir -p "$(MODS_DEST)"; fi
	@for d in $(MOD_DIRS); do \
		src="$(REPO_MODS_DIR)/$$d"; \
		dst="$(MODS_DEST)/$$d"; \
		if [ -e "$$dst" ] && [ ! -L "$$dst" ]; then \
			echo "[ERROR] $$dst exists and is not a symlink; move or remove it first" >&2; \
			exit 1; \
		fi; \
		if [ "$(DRY_RUN)" = "1" ]; then \
			echo "[DRY-RUN] ln -sfn $$src $$dst"; \
		else \
			ln -sfn "$$src" "$$dst"; \
			echo "[LINK] $$dst -> $$src"; \
		fi; \
	done

uninstall:
	@for d in $(MOD_DIRS); do \
		src="$(REPO_MODS_DIR)/$$d"; \
		dst="$(MODS_DEST)/$$d"; \
		if [ ! -L "$$dst" ]; then \
			echo "[SKIP] $$dst is not a symlink"; \
			continue; \
		fi; \
		target=$$(readlink "$$dst"); \
		if [ "$$target" != "$$src" ]; then \
			echo "[SKIP] $$dst points elsewhere ($$target)"; \
			continue; \
		fi; \
		if [ "$(DRY_RUN)" = "1" ]; then \
			echo "[DRY-RUN] rm $$dst"; \
		else \
			rm -f "$$dst"; \
			echo "[UNLINK] $$dst"; \
		fi; \
	done
