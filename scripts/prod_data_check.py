#!/usr/bin/env python3
"""Before a develop -> main release: does parquets-prod hold the data prod would load?

For every config in viz/src/cities/*.json that prod lists (not devOnly, not stage 'dev'), check its
parcel parquet / PMTiles / metadata and parking files: missing in dev, missing in prod, or different
in prod (MD5 or size) from dev. Exit 1 if anything is missing in prod.

    python scripts/prod_data_check.py [--ref origin/develop] [--main-ref origin/main]

Lists both containers through the Blob REST API, so it needs list access (the environment's blob
token, or a SAS) on landeconomics.blob.core.windows.net.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.request

ACCOUNT = "https://landeconomics.blob.core.windows.net"


def listing(container: str) -> dict[str, tuple[str | None, int]]:
    out, marker = {}, ""
    while True:
        url = f"{ACCOUNT}/{container}?restype=container&comp=list&maxresults=5000" + (f"&marker={marker}" if marker else "")
        req = urllib.request.Request(url, headers={"x-ms-version": "2021-08-06"})
        xml = urllib.request.urlopen(req, timeout=60).read().decode()
        for b in re.findall(r"<Blob>(.*?)</Blob>", xml, re.S):
            name = re.search(r"<Name>(.*?)</Name>", b).group(1)
            md5 = re.search(r"<Content-MD5>(.*?)</Content-MD5>", b)
            size = int(re.search(r"<Content-Length>(.*?)</Content-Length>", b).group(1))
            out[name] = (md5.group(1) if md5 else None, size)
        m = re.search(r"<NextMarker>(.+?)</NextMarker>", xml)
        if not m:
            return out
        marker = m.group(1)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ref", default="origin/develop", help="ref whose configs would ship")
    ap.add_argument("--main-ref", default="origin/main", help="ref that is live now")
    args = ap.parse_args()
    dev, prod = listing("parquets-dev"), listing("parquets-prod")
    live = {p.rsplit("/", 1)[-1][:-5] for p in git("ls-tree", "--name-only", f"{args.main_ref}:viz/src/cities").split()}
    missing_any = False
    for path in sorted(git("ls-tree", "--name-only", f"{args.ref}:viz/src/cities").split()):
        key = path[:-5]
        d = json.loads(git("show", f"{args.ref}:viz/src/cities/{path}"))
        if d.get("devOnly") or d.get("stage") == "dev":
            continue
        if d.get("bake"):
            d = {**json.loads(git("show", f"{args.ref}:viz/src/bakes/{d['bake']}.json")), **d}
        files = [d.get("filename"), d.get("pmtilesFilename")]
        if d.get("pmtilesFilename"):
            files.append(d["pmtilesFilename"].replace(".pmtiles", "-metadata.json"))
        if d.get("parkingFilename"):
            p = d["parkingFilename"]
            files += ["parking/" + p, "parking/" + p.replace(".parquet", "-metadata.json")]
        problems = []
        for f in filter(None, files):
            if f not in dev:
                problems.append(f"{f}: not in dev")
            elif f not in prod:
                problems.append(f"{f}: MISSING in prod")
                missing_any = True
            elif dev[f] != prod[f]:
                problems.append(f"{f}: prod differs from dev")
        if problems:
            print(f"{key} ({'live' if key in live else 'new'}):")
            for p in problems:
                print(f"    {p}")
    return 1 if missing_any else 0


if __name__ == "__main__":
    sys.exit(main())
