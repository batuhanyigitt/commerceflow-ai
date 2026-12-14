"""Post a few synthetic support tickets to the local API, the way a helpdesk backend would.

    python3 scripts/send_test_tickets.py            # the first 6 tickets of the eval set
    python3 scripts/send_test_tickets.py --count 30

Standard library only. Reads TICKETS_API_KEY from the environment or .env.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "evals" / "datasets" / "tickets_v1.jsonl"


def load_key() -> str:
    key = os.environ.get("TICKETS_API_KEY", "")
    env_file = ROOT / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("TICKETS_API_KEY="):
                key = line.split("=", 1)[1].strip().strip("'\"")
    if not key:
        sys.exit("TICKETS_API_KEY is not set (env or .env): run `make setup`")
    return key


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://localhost:8000/tickets")
    parser.add_argument("--count", type=int, default=6)
    args = parser.parse_args()
    key = load_key()
    rows = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    failures = 0
    for row in rows[: args.count]:
        body = {"subject": row["subject"], "body": row["body"]}
        request = urllib.request.Request(args.url, data=json.dumps(body).encode(), method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                print(f"{row['id']}: {response.status} {response.read().decode()}")
        except urllib.error.HTTPError as exc:
            failures += 1
            print(f"{row['id']}: {exc.code} {exc.read().decode()}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
