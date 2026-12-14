#!/usr/bin/env python3
"""Build AllWingetPackages.csv from the official winget source index.

Downloads source.msix from the Microsoft CDN, reads the SQLite index inside,
picks the highest version per package id (default channel), drops nightly and
canary packages, and writes a tab-separated CSV in the same format that the
old PowerShell job produced: all fields quoted, CRLF line endings, no BOM.

Usage: python3 update_winget_list.py [--out AllWingetPackages.csv] [--include-nightly]
"""

import argparse
import csv
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

SOURCE_URL = "https://cdn.winget.microsoft.com/cache/source.msix"


def version_key(version: str):
    """Numeric sort key, close to winget's own order.

    - Compare digits in groups (v10 > v9). Letters inside the core do not matter.
    - A tag after '-' or '+' marks a pre-release; it loses against the release of
      the same core version. Plain letter suffixes (3.2.1f) are part of the number.
    """
    nums = tuple(int(x) for x in re.findall(r"\d+", str(version))) or (0,)
    pre = 1 if re.search(r"[-+][a-zA-Z]", str(version)) else 0
    return (-pre, nums)


def is_nightly_canary(pid: str, version) -> bool:
    """True for nightly/canary channel packages."""
    if re.search(r"\.(nightly|canary)(\.\w+)*$", pid, re.IGNORECASE):
        return True   # e.g. .Nightly, .Canary.arm64
    last = pid.split(".")[-1].lower()
    if last.endswith(("nightly", "canary")) and len(last) <= 12:
        return True   # attached form, e.g. XeniaCanary (not Nightingale)
    if re.search(r"[-_ ](nightly|canary)\b", str(version), re.IGNORECASE):
        return True   # version says so, e.g. 1.0.0-canary.31
    return False


USER_AGENT = "focus-apps-version/1.0 (winget package list)"


def fetch_index(cache: str) -> sqlite3.Connection:
    """Download source.msix and extract the SQLite index to a local file."""
    print("Downloading", SOURCE_URL)
    last_error = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(SOURCE_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=120) as response, \
                    open(cache + ".msix", "wb") as out_file:
                shutil.copyfileobj(response, out_file)
            break
        except OSError as error:   # network or HTTP errors
            last_error = error
            print(f"Attempt {attempt + 1} failed:", error)
            time.sleep(5 * (attempt + 1))
    else:
        raise SystemExit("Download failed after 3 attempts: " + str(last_error))
    with zipfile.ZipFile(cache + ".msix") as zf:
        data = zf.read("Public/index.db")
    with open(cache, "wb") as f:
        f.write(data)
    return sqlite3.connect(cache)


def latest_versions(con: sqlite3.Connection):
    """Return {package_id: (name, version)} for the default channel."""
    query = """
        SELECT i.id, n.name, v.version
        FROM manifest m
        JOIN ids i ON i.rowid = m.id
        JOIN names n ON n.rowid = m.name
        JOIN versions v ON v.rowid = m.version
        WHERE m.channel = 1
    """
    best: dict[str, tuple[str, str]] = {}
    for pid, name, version in con.execute(query):
        if pid not in best or version_key(version) > version_key(best[pid][1]):
            best[pid] = (name, version)
    return best


def write_csv(path: str, packages: dict[str, tuple[str, str]]) -> int:
    """Write the CSV. Format matches the old PowerShell export exactly."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter="\t", quoting=csv.QUOTE_ALL,
                            lineterminator="\r\n")
        writer.writerow(["Name", "Id", "Version", "Source"])
        for pid in sorted(packages):
            name, version = packages[pid]
            writer.writerow([name, pid, version, "winget"])
    return len(packages)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="AllWingetPackages.csv")
    parser.add_argument("--json-out", default="",
                        help="also write a JSON file (default: <out>.json)")
    parser.add_argument("--include-nightly", action="store_true",
                        help="keep .Nightly and .Canary packages")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        con = fetch_index(tmp + "/index.db")
        try:
            best = latest_versions(con)
        finally:
            con.close()

    if not args.include_nightly:
        before = len(best)
        for pid in [p for p, (name, ver) in best.items()
                    if is_nightly_canary(p, ver)]:
            del best[pid]
        print("Filtered nightly/canary packages:", before - len(best))

    count = write_csv(args.out, best)

    json_path = args.json_out or re.sub(r"\.csv$", "", args.out) + ".json"
    entries = [{"Name": name, "Id": pid, "Version": ver, "Source": "winget"}
               for pid, (name, ver) in sorted(best.items())]
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)

    print(f"Wrote {args.out}: {count} packages; JSON: {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
