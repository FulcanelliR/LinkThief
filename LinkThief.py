#!/usr/bin/env python3
"""
LinkThief — LinkedIn-to-email enumeration via SerpAPI.

Given a business name, LinkThief searches public LinkedIn profile results
(site:linkedin.com/in "<business>") through SerpAPI, parses each profile slug
into a first/last name, and generates candidate corporate email addresses using
a configurable format.

Design principles:
  1. EVERY result URL is saved (one CSV row per URL) so the operator can audit —
     nothing is silently dropped. False negatives stay visible for review.
  2. Messy slugs are CATEGORIZED, not discarded:
       - clean          : first-last
       - initial_trunc  : first-l  (single-letter last name)
       - credential     : first-last-md / first-l-phd ... (trailing credential)
       - rejected       : any slug whose name tokens contain a digit, or that
                          otherwise can't be turned into a clean first/last
                          (URL saved with a reason instead of a bad guess).
  3. LinkedIn appends a disambiguation serial to many slugs (e.g.
     'john-smith-4a2b9c'); the trailing serial is stripped before parsing so
     those profiles parse cleanly instead of being rejected wholesale.
  4. Optional company-page auto-discovery: given a domain, LinkThief can find the
     linkedin.com/company/<slug> page (filtering out /in/ and /jobs/), with a
     confirmation prompt.

This is DISCOVERY ONLY. It generates candidate addresses from public LinkedIn
result titles/URLs. It does NOT send mail, verify addresses, or test credentials.
Use it only against organizations you are authorized to assess.

Requirements:
    pip install google-search-results
    (provides the `serpapi` module; get an API key at https://serpapi.com)

Usage:
    export SERPAPI_KEY="your_key_here"
    python3 LinkThief.py --business "Acme Corp" --email-domain acme.com \
        --format "{f}{last}" --out ./results

    # or discover the company page from a domain first:
    python3 LinkThief.py --discover-company --domain acme.com

Author: (your name here)
License: (your choice — MIT recommended for a solo release)
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

try:
    from serpapi import search as serp_search
except Exception:
    serp_search = None


# ---- name-token vocabulary ----
HONORIFICS = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sir", "madam", "dame"}
CREDENTIALS = {
    "jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "dds", "dvm", "esq", "mba",
    "pe", "rn", "cpa", "do", "jd", "pmp", "msn", "np", "pa", "edd", "psyd",
}
PARTICLES = {"da", "de", "del", "della", "der", "di", "du", "la", "le", "los",
             "las", "van", "von", "st", "san", "santa"}


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s)
                   if not unicodedata.combining(c))


def normalize_for_email(s: str) -> str:
    s = strip_accents(s).lower()
    for ch in (" ", "'", "-", "."):
        s = s.replace(ch, "")
    return re.sub(r"[^a-z0-9]", "", s)


def render_email(fmt: str, first: str, last: str, email_domain: str) -> str:
    """Render an email from a format string. Tokens: {first} {last} {f} {l}."""
    f, l = normalize_for_email(first), normalize_for_email(last)
    mapping = {"first": f, "last": l, "f": f[:1], "l": l[:1]}
    out = fmt
    for k, v in mapping.items():
        out = out.replace("{" + k + "}", v)
    if "@" not in out:
        out += "@" + email_domain.strip()
    return out


@dataclass
class EmailRow:
    category: str          # clean | initial_trunc | credential | rejected
    linkedin_url: str
    parsed_first: str = ""
    parsed_last: str = ""
    attempted_email: str = ""
    reason: str = ""


def slug_from_url(url: str) -> str:
    """Extract the <slug> from linkedin.com/in/<slug>."""
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url, re.IGNORECASE)
    return m.group(1) if m else ""


def _has_digit(tok: str) -> bool:
    return any(c.isdigit() for c in tok)


def classify_slug(slug: str) -> tuple[str, str, str, str]:
    """Classify a LinkedIn slug and extract (category, first, last, reason).

    Rules:
      - split on '-'.
      - Strip a TRAILING serial token (LinkedIn's disambiguation suffix) first.
      - If ANY remaining name token contains a digit, reject.
      - Strip a leading honorific and a trailing credential.
      - first-last            -> clean
      - first-l (1-char last) -> initial_trunc
      - first-(l|last)-<cred> -> credential
      - everything else       -> rejected with reason.
    """
    if not slug:
        return ("rejected", "", "", "empty slug")

    raw = slug.lower().strip()
    tokens = [t for t in raw.split("-") if t]
    if not tokens:
        return ("rejected", "", "", "no tokens")

    # LinkedIn appends a disambiguation serial to many slugs, e.g.
    # 'john-smith-4a2b9c' or 'john-smith-1a2'. Strip a TRAILING token that is a
    # serial (contains a digit) before the digit check, so these parse cleanly
    # instead of being rejected wholesale. Only the LAST token is treated this
    # way — a digit in a middle token still rejects.
    if len(tokens) > 2 and _has_digit(tokens[-1]):
        tokens = tokens[:-1]

    # Any digit remaining in the (now serial-stripped) name tokens => reject.
    if any(_has_digit(t) for t in tokens):
        return ("rejected", "", "", "slug contains digit(s) / serial")

    # drop leading honorific
    if tokens and tokens[0] in HONORIFICS:
        tokens = tokens[1:]

    # detect & strip a trailing credential token
    credential = ""
    if tokens and tokens[-1] in CREDENTIALS:
        credential = tokens[-1]
        tokens = tokens[:-1]

    if len(tokens) < 2:
        return ("rejected", "", "", "insufficient name tokens after cleanup")

    first = tokens[0]
    last_tokens = tokens[1:]
    last = " ".join(last_tokens)

    is_initial = (len(last_tokens) == 1 and len(last_tokens[0]) == 1)

    if credential:
        return ("credential", first, last, f"trailing credential '{credential}'")
    if is_initial:
        return ("initial_trunc", first, last, "single-letter last name")
    return ("clean", first, last, "")


def discover_company_url(domain: str, api_key: str, business: str = "",
                         assume_yes: bool = False) -> str:
    """Auto-discover the LinkedIn COMPANY page URL from a domain.

    Queries SerpAPI with the DOMAIN (the strong disambiguator) + linkedin.com,
    filters results for the linkedin.com/company/<slug> pattern — skipping /in/
    profiles, /jobs/ posts, and aggregators — rebuilds the canonical
    https://www.linkedin.com/company/<slug>/ and (unless assume_yes) asks the
    operator to confirm before returning it.

    Returns the confirmed canonical URL, or "" if none found / declined.
    """
    if serp_search is None:
        print("[LinkThief] serpapi not installed (pip install google-search-results)")
        return ""
    query = f"{domain} linkedin.com"
    if business:
        query = f"{business} {domain} linkedin.com"
    try:
        params = {"engine": "google", "q": query, "api_key": api_key,
                  "start": 0, "num": 10}
        results = serp_search(params)
    except Exception as e:  # noqa: BLE001
        print(f"[LinkThief] company-URL discovery search failed: {e}")
        return ""
    organic = results.get("organic_results", [])
    slug = ""
    for r in organic:
        link = (r.get("link") or "").strip()
        m = re.search(r"linkedin\.com/company/([^/?#]+)", link, re.I)
        if m:
            slug = m.group(1).strip("/")
            break  # first company-pattern hit wins
    if not slug:
        print(f"[LinkThief] no linkedin.com/company/<slug> found for {domain}")
        return ""
    canonical = f"https://www.linkedin.com/company/{slug}/"
    print(f"[LinkThief] discovered LinkedIn company page: {canonical}")
    if not assume_yes:
        try:
            ans = input("  Use this LinkedIn company URL? [Y/n]: ").strip().lower()
        except EOFError:
            ans = "y"
        if ans in ("n", "no"):
            print("[LinkThief] discovered company URL declined.")
            return ""
    return canonical


def linkedin_search(business: str, api_key: str, max_results: int,
                    sleep_s: float) -> list[str]:
    """Return the list of unique linkedin.com/in/ URLs for the business."""
    if serp_search is None:
        raise RuntimeError("serpapi not installed "
                           "(pip install google-search-results)")
    query = f'site:linkedin.com/in "{business}"'
    seen: set[str] = set()
    urls: list[str] = []
    for start in range(0, max_results, 10):
        print(f"[+] (linkedin) offset {start}")
        params = {"engine": "google", "q": query, "api_key": api_key,
                  "start": start, "num": 10}
        results = serp_search(params)
        organic = results.get("organic_results", [])
        if not organic:
            break   # early termination: no more results
        for r in organic:
            link = (r.get("link") or "").strip()
            if "linkedin.com/in/" in link and link not in seen:
                seen.add(link)
                urls.append(link)
        time.sleep(sleep_s)
    return urls


def build_rows(urls: list[str], email_format: str,
               email_domain: str) -> list[EmailRow]:
    rows: list[EmailRow] = []
    for url in urls:
        slug = slug_from_url(url)
        category, first, last, reason = classify_slug(slug)
        row = EmailRow(category=category, linkedin_url=url,
                       parsed_first=first, parsed_last=last, reason=reason)
        if category != "rejected" and first and last:
            try:
                row.attempted_email = render_email(email_format, first, last,
                                                   email_domain)
            except Exception as e:  # noqa: BLE001
                row.category = "rejected"
                row.reason = f"email render failed: {e}"
        rows.append(row)
    return rows


CSV_COLUMNS = ["category", "linkedin_url", "parsed_first", "parsed_last",
               "attempted_email", "reason"]

# output ordering: clean first, then altered forms, then rejected
_CAT_ORDER = {"clean": 0, "initial_trunc": 1, "credential": 2, "rejected": 3}


def write_csv(rows: list[EmailRow], csv_path: Path) -> None:
    ordered = sorted(rows, key=lambda r: (_CAT_ORDER.get(r.category, 9),
                                          r.parsed_last, r.parsed_first,
                                          r.linkedin_url))
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in ordered:
            w.writerow({k: getattr(r, k) for k in CSV_COLUMNS})


def process(business: str, email_domain: str, email_format: str,
            api_key: str, outdir, max_results: int = 300,
            sleep_s: float = 1.0) -> Path:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    urls = linkedin_search(business, api_key, max_results, sleep_s)
    print(f"[LinkThief] {len(urls)} unique LinkedIn URLs")
    rows = build_rows(urls, email_format, email_domain)
    safe = re.sub(r"[^\w.-]+", "_", business).strip("_") or "business"
    csv_path = outdir / f"linkthief_{safe}.csv"
    write_csv(rows, csv_path)

    counts: dict[str, int] = {}
    for r in rows:
        counts[r.category] = counts.get(r.category, 0) + 1
    print(f"[LinkThief] categories: {counts}")
    print(f"[LinkThief] CSV: {csv_path}")
    return csv_path


def _get_api_key(cli_key: str | None) -> str:
    key = cli_key or os.getenv("SERPAPI_KEY") or os.getenv("SERPAPI_API_KEY") or ""
    if not key:
        try:
            key = input("SerpAPI key: ").strip()
        except EOFError:
            key = ""
    return key


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="LinkThief — LinkedIn-to-email enumeration via SerpAPI "
                    "(discovery only; use only with authorization).",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--business", help="Business name exactly as it appears on "
                                      "LinkedIn (e.g. \"Acme Corp\").")
    p.add_argument("--email-domain", default="",
                   help="Corporate email domain for generated addresses "
                        "(e.g. acme.com).")
    p.add_argument("--format", dest="email_format", default="{first}.{last}",
                   help="Email format. Tokens: {first} {last} {f} {l}. "
                        "e.g. {f}{last}=jsmith  {first}.{last}=john.smith "
                        "(default: {first}.{last}).")
    p.add_argument("--out", default="./linkthief_out",
                   help="Output directory (default: ./linkthief_out).")
    p.add_argument("--max-results", type=int, default=300,
                   help="Max SerpAPI results to page through (default: 300).")
    p.add_argument("--sleep", type=float, default=1.0,
                   help="Seconds between SerpAPI pages (default: 1.0).")
    p.add_argument("--api-key", default=None,
                   help="SerpAPI key (else SERPAPI_KEY env, else prompt).")
    p.add_argument("--discover-company", action="store_true",
                   help="Discover the linkedin.com/company page from --domain "
                        "and exit.")
    p.add_argument("--domain", default="",
                   help="Domain for --discover-company (e.g. acme.com).")
    p.add_argument("--yes", action="store_true",
                   help="Assume yes to confirmation prompts (automation).")
    args = p.parse_args(argv)

    if serp_search is None:
        print("ERROR: serpapi module not found. Install with:\n"
              "    pip install google-search-results", file=sys.stderr)
        return 2

    api_key = _get_api_key(args.api_key)
    if not api_key:
        print("ERROR: no SerpAPI key provided.", file=sys.stderr)
        return 2

    if args.discover_company:
        if not args.domain:
            print("ERROR: --discover-company requires --domain.", file=sys.stderr)
            return 2
        url = discover_company_url(args.domain, api_key, args.business or "",
                                   assume_yes=args.yes)
        print(url or "(none)")
        return 0 if url else 1

    if not args.business:
        try:
            args.business = input("Business name (exact, as on LinkedIn): ").strip()
        except EOFError:
            args.business = ""
    if not args.business:
        print("ERROR: --business is required.", file=sys.stderr)
        return 2
    if not args.email_domain:
        try:
            args.email_domain = input("Email domain (e.g. acme.com): ").strip()
        except EOFError:
            args.email_domain = ""

    process(args.business, args.email_domain, args.email_format, api_key,
            args.out, max_results=args.max_results, sleep_s=args.sleep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
