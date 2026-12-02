"""Command line entry points: python -m commerceflow.cli <command>"""

from __future__ import annotations

import argparse
import sys

from commerceflow.config import Settings, load_dotenv


def cmd_migrate(settings: Settings, _args: argparse.Namespace) -> int:
    from commerceflow.db.migrate import apply

    settings.require("database_url")
    applied = apply(settings.database_url)
    print(f"applied: {applied}" if applied else "database is up to date")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(prog="commerceflow")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="apply pending SQL migrations").set_defaults(func=cmd_migrate)
    args = parser.parse_args(argv)
    return int(args.func(settings, args))


if __name__ == "__main__":
    sys.exit(main())
