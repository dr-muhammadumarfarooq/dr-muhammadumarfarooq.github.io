#!/usr/bin/env python3
"""Refresh Google Scholar counts from the configured profile.

If SCHOLAR_SERPAPI_KEY is set, use SerpApi's Google Scholar Author API to
retrieve the original profile HTML. Otherwise, request the public page directly.
Both sources and local imports pass through the same profile and ID checks.

If automated access is unavailable, open the public profile, show all papers,
save the HTML outside the repository, then run
python bin/update_scholar_citations.py --scholar-html /path/to/profile.html --as-of YYYY-MM-DD
Only the validated counts belong in Git. Never commit the saved profile.
"""

import argparse
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import bibtexparser
import requests
import yaml
from bs4 import BeautifulSoup

SCHOLAR = Path("_data/citations.yml")
CROSSREF = Path("_data/crossref_citations.yml")
PROFILE = "https://scholar.google.com/citations"
SERPAPI = "https://serpapi.com/search"
WORKS = "https://api.crossref.org/works"


def report(message, warning=False):
    print(("::warning::" if warning else "") + message, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print("- " + message, file=summary)


def read_snapshot(path):
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("papers"), dict):
        raise ValueError(f"Invalid existing snapshot in {path}")
    return data


def save_snapshot(path, papers, day):
    snapshot = {"metadata": {"last_updated": day}, "papers": papers}
    if read_snapshot(path) == snapshot:
        return
    # Never leave a half-written snapshot on a timeout or disk error.
    tmp = NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8")
    try:
        with tmp:
            yaml.safe_dump(snapshot, tmp, width=1000, sort_keys=True)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def parse_profile(html, user):
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("tr.gsc_a_tr")
    if not rows or soup.select_one("button#gsc_bpf_more:not([disabled])"):
        raise ValueError("Missing or incomplete Scholar publication list")
    papers = {}
    for row in rows:
        title = row.select_one("a.gsc_a_at[href]")
        count = row.select_one(".gsc_a_ac")
        year = row.select_one(".gsc_a_y, .gsc_a_h")
        if not title or not title.get_text(strip=True) or count is None:
            raise ValueError("Incomplete Scholar publication row")
        params = parse_qs(urlsplit(title["href"]).query)
        key = params.get("citation_for_view", [""])[0]
        if not re.fullmatch(re.escape(user) + r":[\w-]+", key) or key in papers:
            raise ValueError("Wrong profile, missing ID or duplicate Scholar record")
        value = count.get_text(strip=True)
        # Scholar renders an empty citation link for uncited publications.
        if value and not re.fullmatch(r"[0-9]+|[0-9]{1,3}(,[0-9]{3})+", value):
            raise ValueError("Invalid Scholar citation count")
        papers[key] = {
            "title": title.get_text(" ", strip=True),
            "year": year.get_text(strip=True) if year else "Unknown Year",
            "citations": int(value.replace(",", "") or "0"),
        }
    return papers


def fetch_author_html(user, key):
    # Raw HTML preserves the difference between an empty citation link (0)
    # and a missing field. Never forward the API key to a redirect target.
    try:
        response = requests.get(
            SERPAPI,
            params={
                "engine": "google_scholar_author",
                "author_id": user,
                "num": 100,
                "hl": "en",
                "output": "html",
                "api_key": key,
            },
            timeout=(5, 35),
            allow_redirects=False,
        )
    except requests.RequestException:
        # requests exceptions can contain the full URL, including the key.
        raise ValueError("SerpApi request failed or timed out") from None
    if response.status_code != 200:
        raise ValueError(f"SerpApi returned HTTP {response.status_code}")
    return response.content


def fetch_profile(user):
    # One public page contains up to 100 papers. Do not follow challenge redirects.
    response = requests.get(
        PROFILE, params={"user": user, "hl": "en", "pagesize": 100},
        timeout=(5, 15), allow_redirects=False,
    )
    if response.status_code == 429 or "/sorry/" in response.headers.get("Location", ""):
        raise ValueError(f"Google Scholar rate-limited the profile request (HTTP {response.status_code})")
    if response.status_code != 200:
        raise ValueError(f"Scholar returned HTTP {response.status_code}")
    return response.content


def fetch_crossref():
    entries = bibtexparser.loads(Path("_bibliography/papers.bib").read_text(encoding="utf-8")).entries
    dois = {entry["doi"].lower() for entry in entries if entry.get("doi")}
    if not dois:
        raise ValueError("No DOIs found in bibliography")
    papers = {}
    # Crossref combines repeated DOI filters with OR. Keep request URLs short.
    ordered = sorted(dois)
    for start in range(0, len(ordered), 25):
        batch = ordered[start:start + 25]
        response = requests.get(
            WORKS,
            params={
                "filter": ",".join("doi:" + doi for doi in batch),
                "select": "DOI,is-referenced-by-count",
                "rows": len(batch),
            },
            timeout=(5, 20),
        )
        response.raise_for_status()
        for item in response.json()["message"]["items"]:
            doi = item["DOI"].lower()
            count = item.get("is-referenced-by-count")
            if doi not in batch or doi in papers or type(count) is not int or count < 0:
                raise ValueError("Invalid Crossref record")
            papers[doi] = count
    if papers.keys() != dois:
        raise ValueError(f"Crossref returned only {len(papers)} of {len(dois)} DOIs")
    return papers


def refresh(force=False, fallback=False, scholar_html=None, as_of=None):
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    user = yaml.safe_load(Path("_data/socials.yml").read_text(encoding="utf-8"))["scholar_userid"]
    previous = read_snapshot(SCHOLAR)
    last = previous.get("metadata", {}).get("last_updated", "")
    day = as_of or today
    if day > today or day < last:
        raise ValueError("Refusing a future or older Scholar snapshot")
    if last == today and not (force or scholar_html) and previous.get("papers"):
        report(f"Scholar already checked on {today}.")
        return

    key = os.getenv("SCHOLAR_SERPAPI_KEY", "").strip()
    try:
        if scholar_html:
            source = "saved profile"
            html = scholar_html.read_bytes()
        elif key:
            source = "SerpApi Google Scholar Author API"
            print(f"Reading {source}...", flush=True)
            html = fetch_author_html(user, key)
        else:
            source = "public Google Scholar profile"
            print(f"Reading {source}...", flush=True)
            html = fetch_profile(user)
        papers = parse_profile(html, user)
        missing = previous.get("papers", {}).keys() - papers.keys()
        if missing:
            raise ValueError(f"Scholar response omitted {len(missing)} saved papers")
    except (requests.RequestException, ValueError) as exc:
        if not fallback or scholar_html:
            raise
        report(f"Scholar refresh failed via {source} ({exc}). Last Scholar snapshot: {last or 'none'}.", warning=True)
        if not key:
            report("To enable the Scholar API, configure SCHOLAR_SERPAPI_KEY in Actions secrets and run the workflow with require_scholar enabled.")
        crossref = fetch_crossref()
        save_snapshot(CROSSREF, crossref, today)
        report(f"Verified separate Crossref counts for {len(crossref)} DOIs on {today}.")
        return

    save_snapshot(SCHOLAR, papers, day)
    report(f"Verified Google Scholar counts for {len(papers)} papers on {day} via {source}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Ignore the same-day cache")
    parser.add_argument("--crossref-fallback", action="store_true", help="Refresh separate Crossref counts if Scholar is unavailable")
    parser.add_argument("--scholar-html", type=Path, help="Read a saved Google Scholar profile instead of making a network request")
    parser.add_argument("--as-of", type=date.fromisoformat, help="Date of the saved profile (YYYY-MM-DD)")
    args = parser.parse_args()
    if bool(args.scholar_html) != bool(args.as_of):
        parser.error("--scholar-html and --as-of must be supplied together")
    try:
        refresh(args.force, args.crossref_fallback, args.scholar_html, args.as_of.isoformat() if args.as_of else None)
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        report(f"Citation refresh failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
