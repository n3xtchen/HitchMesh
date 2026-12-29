"""Top-level CLI entry point for HitchMesh (placeholder expanded in stages 2-4)."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hm", description="HitchMesh CLI")
    parser.add_argument("--version", action="version", version=f"hitchmesh {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("version", help="Show version information")

    args = parser.parse_args(argv)
    if args.command == "version":
        print(f"hitchmesh {__version__}")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
