"""Top-level CLI entry point for HitchMesh (`hm`)."""

from __future__ import annotations

import subprocess
import sys

from . import __version__, bundle, case_store, herdr, orchestrator, paths, session, wiring
from .adapters import get_adapter, list_adapters
from .ops import doctor, install, migrate

ORCHESTRATOR_COMMANDS = frozenset(
    {"init", "spawn", "wait", "status", "cleanup", "list", "prune"}
)


def _version_string() -> str:
    commit = ""
    try:
        proc = subprocess.run(
            ["git", "-C", str(paths.REPO_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            commit = proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    if commit:
        return f"hitchmesh {__version__} ({commit})"
    return f"hitchmesh {__version__}"


def _print_help(stream=None) -> None:
    agents = ", ".join(a.name for a in list_adapters())
    print(
        "Usage: hm <command> [args...]\n\n"
        "Commands:\n"
        "  init, spawn, wait, status, cleanup, list, prune  Orchestrate sub-agents\n"
        "  term <subcommand> [args...]                      Pass through to herdr-core (hc)\n"
        "  session <subcommand> [args...]                   Query terminal session records\n"
        "  bundle <subcommand> [args...]                    Bind and pack run bundles\n"
        "  case <subcommand> [args...]                      Manage local/remote case archive\n"
        f"  extract <agent> [args...]                        Extract sessions ({agents})\n"
        "  install [component...] [--dry-run]               Install cli, hooks, mods, skills\n"
        "  uninstall [component...] [--dry-run]             Uninstall cli, hooks, mods, skills\n"
        "  doctor [--json]                                  Run read-only environment diagnostics\n"
        "  migrate --from-hc [--dry-run|--rollback ID]      Migrate or roll back legacy hc-* setup\n"
        "  version                                          Show version information\n",
        file=stream or sys.stdout,
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        _print_help()
        return 0
    cmd, rest = args[0], args[1:]
    if cmd in ("version", "--version"):
        print(_version_string())
        return 0
    if cmd in ORCHESTRATOR_COMMANDS:
        wiring.configure_default_orchestrator()
        return int(orchestrator.main([cmd, *rest]))
    if cmd == "term":
        return int(herdr.term_cli(rest))
    if cmd == "session":
        return int(session.main(rest))
    if cmd == "bundle":
        return int(bundle.main(rest))
    if cmd == "case":
        return int(case_store.main(rest))
    if cmd == "install":
        return int(install.install_main(rest))
    if cmd == "uninstall":
        return int(install.uninstall_main(rest))
    if cmd == "doctor":
        return int(doctor.doctor_main(rest))
    if cmd == "migrate":
        return int(migrate.migrate_main(rest))
    if cmd == "extract":
        if not rest or rest[0] in ("-h", "--help"):
            names = ", ".join(a.name for a in list_adapters())
            stream = sys.stdout if rest else sys.stderr
            print(f"Usage: hm extract <agent> [args...]\nAgents: {names}", file=stream)
            return 0 if rest else 2
        agent_name, agent_args = rest[0], rest[1:]
        adapter = get_adapter(agent_name)
        if adapter is None:
            names = ", ".join(a.name for a in list_adapters())
            print(f"hm extract: unknown agent '{agent_name}' (available: {names})", file=sys.stderr)
            return 2
        return int(adapter.extract_cli(agent_args))

    print(f"hm: unknown command '{cmd}'", file=sys.stderr)
    _print_help(stream=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
