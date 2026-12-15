"""Fetch a county's manually downloaded source files from the private Azure container.

Layout (docs/county-primitive.md, "Raw source files"):
    civicmapper-raw-sources/<iso3166-1>/<iso3166-2>/<fips>-<name>/<year>/<file as downloaded>

Files keep the names the assessor published; each Source maps them to the local name its row
module reads (Source.raw_files) and the folder it reads them from (Source.raw_dir). A file that
already exists locally is never downloaded again.

Auth, first that works:
  1. `az login` / CI OIDC via azure-identity's DefaultAzureCredential (Storage Blob Data Reader
     on the container). No keys in files.
  2. CIVICMAPPER_RAW_SOURCES_SAS: a read+list user-delegation SAS for the container.
  3. Nothing: plain HTTPS, for cloud sessions whose network proxy adds the credential itself.

CLI:  python raw_sources.py 48121          # fetch (if missing) every raw file for that county
      python raw_sources.py 48121 --list   # list what the container holds for it
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.parse
from pathlib import Path

import requests

from county_registry import COUNTIES, County, Source

ACCOUNT_URL = "https://landeconomics.blob.core.windows.net"
CONTAINER = "civicmapper-raw-sources"
API_VERSION = "2021-08-06"   # x-ms-version; OAuth bearer auth needs 2017-11-09 or later
HERE = Path(__file__).resolve().parent


def log(msg: str) -> None:
    print(msg, flush=True)


def _auth() -> tuple[dict, str]:
    """(headers, query-string suffix) for requests to the container."""
    headers = {"x-ms-version": API_VERSION}
    try:
        from azure.identity import DefaultAzureCredential
        tok = DefaultAzureCredential(exclude_interactive_browser_credential=True).get_token(
            "https://storage.azure.com/.default")
        headers["Authorization"] = f"Bearer {tok.token}"
        return headers, ""
    except Exception:  # not installed, or no login available
        pass
    sas = os.environ.get("CIVICMAPPER_RAW_SOURCES_SAS", "").lstrip("?")
    return headers, sas


def _url(blob: str, query: str = "") -> str:
    qs = "&".join(q for q in (query, _AUTH[1]) if q)
    path = f"{ACCOUNT_URL}/{CONTAINER}" + (f"/{urllib.parse.quote(blob)}" if blob else "")
    return path + (f"?{qs}" if qs else "")


_AUTH: tuple[dict, str] = ({}, "")


def list_blobs(prefix: str) -> list[tuple[str, int]]:
    r = requests.get(_url("", f"restype=container&comp=list&prefix={urllib.parse.quote(prefix)}"),
                     headers=_AUTH[0], timeout=60)
    r.raise_for_status()
    names = re.findall(r"<Name>(.*?)</Name>", r.text)
    sizes = [int(s) for s in re.findall(r"<Content-Length>(\d+)</Content-Length>", r.text)]
    return list(zip(names, sizes))


def download(blob: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with requests.get(_url(blob), headers=_AUTH[0], stream=True, timeout=120) as r:
        if r.status_code in (401, 403):
            raise SystemExit(f"{r.status_code} reading {CONTAINER}/{blob}: run `az login` (and have "
                             "Storage Blob Data Reader on the container) or set CIVICMAPPER_RAW_SOURCES_SAS")
        r.raise_for_status()
        total = int(r.headers.get("Content-Length", 0))
        done, step = 0, 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 22):
                f.write(chunk)
                done += len(chunk)
                if total and done * 10 // total > step:
                    step = done * 10 // total
                    log(f"    {dest.name}: {done / 1e6:,.0f} / {total / 1e6:,.0f} MB")
    tmp.replace(dest)


def ensure_raw(c: County, s: Source) -> None:
    """Download any of the source's raw files that are missing locally."""
    if not s.raw_files:
        return
    global _AUTH
    local_dir = HERE / "data" / s.raw_dir
    missing = {loc: blob for loc, blob in s.raw_files.items() if not (local_dir / loc).exists()}
    if not missing:
        return
    if not _AUTH[0]:
        _AUTH = _auth()
    prefix = f"{c.raw_prefix}{s.year}/"
    for loc, blob in missing.items():
        log(f"  fetching {CONTAINER}/{prefix}{blob} -> {local_dir / loc}")
        download(prefix + blob, local_dir / loc)


def main() -> None:
    global _AUTH
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fips")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    c = COUNTIES.get(args.fips) or sys.exit(f"{args.fips} not in county_registry")
    _AUTH = _auth()
    if args.list:
        for name, size in list_blobs(c.raw_prefix):
            log(f"{size / 1e6:9.1f} MB  {name}")
        return
    for s in c.sources:
        ensure_raw(c, s)
    log("raw sources present")


if __name__ == "__main__":
    main()
