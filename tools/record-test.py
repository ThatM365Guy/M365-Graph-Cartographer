"""Record that a scenario script ran end to end in the owner's dev tenant.

Run it yourself, straight after a clean run of the script in your dev tenant:

  python tools/record-test.py copilot-oversharing.ps1

It writes today's date and the script's current SHA-256 into scripts/tested.json, with "environment": "dev tenant".
Nothing else is recorded: never a tenant name, tenant ID, domain or user (the build fails on any other field).
The page then shows "Tested" for that script until the script changes; after a change it shows "Changed since last
test" until you test it again and rerun this. Standard library only; it never touches a tenant or the network.
"""
import argparse
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scanner"))
import build_page  # noqa: E402

SCRIPTS = os.path.join(ROOT, "scripts", "scenarios")
TESTED = os.path.join(ROOT, "scripts", "tested.json")


def record(name: str, today: datetime.date | None = None, scripts: str = SCRIPTS, tested: str = TESTED) -> dict:
    name = os.path.basename(name)
    if not name.endswith(".ps1"):
        name += ".ps1"
    path = os.path.join(scripts, name)
    if not os.path.exists(path):
        raise SystemExit(f"record-test: no script called {name} in {scripts}")
    rec = build_page.load_tested(tested, scripts)   # refuses a record that is already malformed
    rec[name] = {"tested": (today or datetime.date.today()).isoformat(), "sha256": build_page.script_hash(path),
                 "environment": "dev tenant"}
    with open(tested, "w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(sorted(rec.items())), f, indent=2)
        f.write("\n")
    return rec[name]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Record a clean dev-tenant run of a scenario script in scripts/tested.json.")
    ap.add_argument("script", help="the script file name, for example copilot-oversharing.ps1")
    a = ap.parse_args(argv)
    entry = record(a.script)
    print(f"recorded {os.path.basename(a.script)}: tested {entry['tested']}, sha256 {entry['sha256'][:12]}…")
    print("Commit scripts/tested.json, then rebuild the page (python scanner/build_page.py).")


if __name__ == "__main__":
    main()
