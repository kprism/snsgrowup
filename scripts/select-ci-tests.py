#!/usr/bin/env python3
"""Choose app suites from the actual changed paths; unknown/shared changes run all."""
import argparse
import subprocess

APPS = {
    "accounts", "analytics", "contents", "dashboard", "growth",
    "press_accounts", "publishing", "shorts", "social_channels",
}
DEPENDENTS = {
    "social_channels": {"analytics", "contents", "dashboard", "growth", "publishing", "shorts"},
    "contents": {"dashboard", "growth", "publishing", "shorts"},
    "press_accounts": {"contents", "dashboard", "publishing", "growth"},
    "publishing": {"dashboard", "growth", "analytics"},
    "shorts": {"growth", "publishing"},
    "growth": {"analytics", "dashboard"},
    "analytics": {"dashboard", "growth"},
    "dashboard": set(),
}
SMOKE = "accounts.test_deployment"


def choose(paths):
    selected = set()
    for path in paths:
        parts = path.split("/")
        root = parts[0]
        if root in {"docs"} or (len(parts) == 1 and path.lower().endswith(".md")):
            continue
        app = parts[1] if root == "templates" and len(parts) > 2 else root
        if app not in APPS or app == "accounts" or "migrations" in parts:
            return []  # Full Django discovery for shared/unknown changes.
        selected.add(app)
    previous = None
    while selected != previous:
        previous = selected.copy()
        for app in previous:
            selected.update(DEPENDENTS.get(app, set()))
    return [SMOKE, *sorted(selected)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()
    if not args.base or set(args.base) == {"0"}:
        return
    try:
        result = subprocess.check_output(
            ["git", "diff", "--name-only", "--no-renames", "-z", args.base, args.head, "--"],
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return  # Unknown comparison point: run full suite.
    paths = [item.decode("utf-8", errors="replace") for item in result.split(b"\0") if item]
    print(" ".join(choose(paths)))


if __name__ == "__main__":
    main()
