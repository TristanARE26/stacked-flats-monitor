#!/usr/bin/env python3
"""
Weekly stacked flats monitor — runs the permit scan and sends a Pushover notification.
Reads PUSHOVER_USER and PUSHOVER_TOKEN from environment (set via GitHub Actions secrets).
"""

import json
import os
import subprocess
import sys
import urllib.request
import urllib.parse
from pathlib import Path

FETCH_SCRIPT = Path(__file__).parent / "fetch_permits.py"


def send_pushover(title: str, message: str):
    data = urllib.parse.urlencode({
        "token":   os.environ["PUSHOVER_TOKEN"],
        "user":    os.environ["PUSHOVER_USER"],
        "title":   title,
        "message": message,
    }).encode()
    req = urllib.request.Request(
        "https://api.pushover.net/1/messages.json",
        data=data,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        result = json.loads(resp.read())
    if result.get("status") != 1:
        raise RuntimeError(f"Pushover error: {result}")


def parse_results(output: str) -> list[str]:
    """Extract confirmed NR-zone project lines from script output."""
    lines = output.splitlines()
    projects = []
    in_results = False
    past_header = False
    for line in lines:
        if "=== STACKED FLATS" in line:
            in_results = True
            continue
        if in_results and line.startswith("==="):
            break
        if in_results and not past_header:
            if line.startswith("-"):  # separator line marks end of header
                past_header = True
            continue
        if in_results and past_header and line.strip() and not line.startswith(" "):
            projects.append(line.strip())
    return projects


def main():
    result = subprocess.run(
        [sys.executable, str(FETCH_SCRIPT), "--days", "7"],
        capture_output=True,
        text=True,
    )

    print(result.stdout)
    if result.returncode != 0:
        print(f"STDERR: {result.stderr}", file=sys.stderr)

    projects = parse_results(result.stdout)

    if projects:
        body = f"Found {len(projects)} new project(s):\n\n" + "\n".join(projects)
        title = f"Seattle Stacked Flats — {len(projects)} New Permit(s)"
    else:
        body = "No new stacked flat permits filed in NR zones this week."
        title = "Seattle Stacked Flats — Nothing New"

    send_pushover(title, body)
    print(f"\nPushover sent: {title}")


if __name__ == "__main__":
    main()
