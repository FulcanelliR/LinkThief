#!/usr/bin/env python3
"""
LinkThief, LinkedIn-to-email enumeration via SerpAPI.

Given a business name, LinkThief searches public LinkedIn profile results
(site:linkedin.com/in "<business>") through SerpAPI, reads the name, role and
summary that LinkedIn exposes in each search result, and generates candidate
corporate email addresses.

Every result is written to a CSV, tagged by category, so the operator can audit
what was kept, altered, or rejected (nothing is dropped silently). A plain spray
list of every generated address is written alongside it.

Categories:
  clean          first-last
  initial_trunc  first-l (single-letter last name)
  credential     first-last-md, first-l-phd ... (trailing credential)
  rejected       a name that cannot be formed cleanly (saved with a reason)

This is DISCOVERY ONLY. It reads public LinkedIn result titles, URLs and
summaries and generates candidate addresses. It does NOT send mail, verify
addresses, or test credentials. Use it only against organizations you are
authorized to assess.

Requirements:
    pip install serpapi
    (official SerpApi client; get an API key at https://serpapi.com)

Usage:
    export SERPAPI_KEY="your_key_here"
    python3 LinkThief.py --business "Acme Corp" --email-domain acme.com \
        --format "{f}{last}" --out ./results

    # omit --format to generate the common patterns for every name:
    python3 LinkThief.py --business "Acme Corp" --email-domain acme.com

    # discover the company page from a domain:
    python3 LinkThief.py --discover-company --domain acme.com

Author: Fulcanelli Rosetta
License: GNU Affero General Public License v3.0 (AGPL-3.0). See LICENSE.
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
    import serpapi
except Exception:
    serpapi = None


HONORIFICS = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sir", "madam", "dame"}
CREDENTIALS = {
    "jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "dds", "dvm", "esq", "mba",
    "pe", "rn", "cpa", "do", "jd", "pmp", "msn", "np", "pa", "edd", "psyd",
}

# Patterns used when the operator does not supply --format.
DEFAULT_FORMATS = ["{first}.{last}", "{f}{last}", "{first}{last}",
                   "{first}", "{f}.{last}", "{first}{l}"]


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s)
                   if not unicodedata.combining(c))


def normalize_for_email(s: str) -> str:
    s = strip_accents(s).lower()
    for ch in (" ", "'", "-", "."):
        s = s.replace(ch, "")
    return re.sub(r"[^a-z0-9]", "", s)


def render_email(fmt: str, first: str, last: str, email_domain: str) -> str:
    """Render one email from a format string. Tokens: {first} {last} {f} {l}."""
    f, l = normalize_for_email(first), normalize_for_email(last)
    mapping = {"first": f, "last": l, "f": f[:1], "l": l[:1]}
    out = fmt
    for k, v in mapping.items():
        out = out.replace("{" + k + "}", v)
    if "@" not in out:
        out += "@" + email_domain.strip()
    return out


def emails_for(formats: list[str], first: str, last: str,
               email_domain: str) -> list[str]:
    """Render every format for one name, de-duplicated, order preserved."""
    out: list[str] = []
    seen: set[str] = set()
    for fmt in formats:
        try:
            e = render_email(fmt, first, last, email_domain)
        except Exception:  # noqa: BLE001
            continue
        if e and e not in seen:
            seen.add(e)
            out.append(e)
    return out


@dataclass
class Hit:
    url: str
    title: str = ""
    snippet: str = ""


@dataclass
class EmailRow:
    category: str          # clean | initial_trunc | credential | rejected
    linkedin_url: str
    parsed_first: str = ""
    parsed_last: str = ""
    name_source: str = ""  # title | slug
    headline: str = ""     # role/company text from the result title
    about: str = ""        # result snippet
    attempted_emails: str = ""
    reason: str = ""


def slug_from_url(url: str) -> str:
    """Extract the <slug> from linkedin.com/in/<slug>."""
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url, re.IGNORECASE)
    return m.group(1) if m else ""


def _has_digit(tok: str) -> bool:
    return any(c.isdigit() for c in tok)


def name_from_tokens(tokens: list[str]) -> tuple[str, str, str, str]:
    """Turn name tokens into (category, first, last, reason).

    Strips a trailing LinkedIn serial, a leading honorific and a trailing
    credential. Any digit left in a name token rejects the name.
    """
    tokens = [t for t in tokens if t]
    if not tokens:
        return ("rejected", "", "", "no name tokens")
    if len(tokens) > 2 and _has_digit(tokens[-1]):
        tokens = tokens[:-1]
    if any(_has_digit(t) for t in tokens):
        return ("rejected", "", "", "name contains digit(s) / serial")
    if tokens[0] in HONORIFICS:
        tokens = tokens[1:]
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


def classify_slug(slug: str) -> tuple[str, str, str, str]:
    """Classify a LinkedIn URL slug into (category, first, last, reason)."""
    if not slug:
        return ("rejected", "", "", "empty slug")
    return name_from_tokens(slug.lower().strip().split("-"))


def tokens_from_name(name: str) -> list[str]:
    """Split a human name string into lowercased alphabetic tokens."""
    name = strip_accents(name).lower().replace("'", "")
    name = re.sub(r"[^a-z\s-]", " ", name)
    return [p for p in re.split(r"[\s-]+", name) if p]


def parse_title(title: str) -> tuple[str, str]:
    """Split a LinkedIn result title into (name, headline).

    Titles look like 'First Last - Role - Company | LinkedIn'. Returns the name
    segment and the remaining role/company text (may be empty).
    """
    if not title:
        return ("", "")
    head = re.split(r"\s*[|·]\s*", title)[0].strip()  # drop '| LinkedIn' tail
    head = re.sub(r"^\(\d+\)\s*", "", head)                # drop '(3)' notif count
    parts = [p.strip() for p in head.split(" - ") if p.strip()]
    if not parts:
        return ("", "")
    return (parts[0], " - ".join(parts[1:]))


def build_rows(hits: list[Hit], formats: list[str],
               email_domain: str) -> list[EmailRow]:
    rows: list[EmailRow] = []
    for h in hits:
        name, headline = parse_title(h.title)
        category, first, last, reason, source = ("rejected", "", "", "", "")
        if name:
            category, first, last, reason = name_from_tokens(tokens_from_name(name))
            source = "title"
        if category == "rejected":
            s_cat, s_first, s_last, s_reason = classify_slug(slug_from_url(h.url))
            if s_cat != "rejected":
                category, first, last, reason, source = \
                    s_cat, s_first, s_last, s_reason, "slug"
            elif not name:
                reason = s_reason
        row = EmailRow(category=category, linkedin_url=h.url,
                       parsed_first=first, parsed_last=last, name_source=source,
                       headline=headline, about=h.snippet, reason=reason)
        if category != "rejected" and first and last:
            row.attempted_emails = ";".join(
                emails_for(formats, first, last, email_domain))
        rows.append(row)
    return rows


CSV_COLUMNS = ["category", "linkedin_url", "parsed_first", "parsed_last",
               "name_source", "headline", "about", "attempted_emails", "reason"]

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


def write_email_list(rows: list[EmailRow], path: Path) -> int:
    """Write every generated address, one per line, de-duplicated and sorted."""
    seen: set[str] = set()
    for r in rows:
        if not r.attempted_emails:
            continue
        for e in r.attempted_emails.split(";"):
            e = e.strip()
            if e:
                seen.add(e)
    emails = sorted(seen)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(emails))
        if emails:
            f.write("\n")
    return len(emails)


def make_client(api_key: str):
    return serpapi.Client(api_key=api_key) if serpapi is not None else None


def search_with_backoff(client, params: dict, max_retries: int = 4) -> dict:
    """Call client.search; retry with exponential backoff on 503 / rate limits.

    SerpAPI (via Google) throttles aggressively; a fixed fast cadence trips 503s.
    Returns {} if all retries fail so the caller degrades instead of crashing.
    """
    delay = 2.0
    for attempt in range(max_retries + 1):
        try:
            res = client.search(params)
            err = res.get("error") or "" if hasattr(res, "get") else ""
            if err and any(s in err.lower()
                           for s in ("503", "rate", "too many", "temporarily")):
                raise RuntimeError(err)
            return res
        except Exception as e:  # noqa: BLE001
            if attempt >= max_retries:
                print(f"[LinkThief] SerpAPI still failing after {max_retries} "
                      f"retries ({e}); stopping pagination early")
                return {}
            print(f"[LinkThief] SerpAPI throttled/error ({e}); backing off "
                  f"{delay:.0f}s (retry {attempt + 1}/{max_retries})")
            time.sleep(delay)
            delay *= 2
    return {}


def linkedin_search(client, business: str, max_results: int,
                    sleep_s: float) -> list[Hit]:
    """Return unique linkedin.com/in/ hits (url, title, snippet) for a business."""
    query = f'site:linkedin.com/in "{business}"'
    seen: set[str] = set()
    hits: list[Hit] = []
    for start in range(0, max_results, 10):
        print(f"[+] (linkedin) offset {start}")
        params = {"engine": "google", "q": query, "start": start, "num": 10}
        results = search_with_backoff(client, params)
        organic = results.get("organic_results", []) if hasattr(results, "get") else []
        if not organic:
            break
        for r in organic:
            link = (r.get("link") or "").strip()
            if "linkedin.com/in/" in link and link not in seen:
                seen.add(link)
                hits.append(Hit(url=link,
                                title=(r.get("title") or "").strip(),
                                snippet=(r.get("snippet") or "").strip()))
        time.sleep(sleep_s)
    return hits


def discover_company_url(client, domain: str, business: str = "",
                         assume_yes: bool = False) -> str:
    """Discover the linkedin.com/company page URL from a domain, with a prompt."""
    if client is None:
        print("[LinkThief] serpapi not installed (pip install serpapi)")
        return ""
    query = f"{business} {domain} linkedin.com".strip() if business \
        else f"{domain} linkedin.com"
    results = search_with_backoff(
        client, {"engine": "google", "q": query, "start": 0, "num": 10})
    organic = results.get("organic_results", []) if hasattr(results, "get") else []
    slug = ""
    for r in organic:
        link = (r.get("link") or "").strip()
        m = re.search(r"linkedin\.com/company/([^/?#]+)", link, re.I)
        if m:
            slug = m.group(1).strip("/")
            break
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


def process(client, business: str, email_domain: str, formats: list[str],
            outdir, max_results: int = 300, sleep_s: float = 1.0) -> Path:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    hits = linkedin_search(client, business, max_results, sleep_s)
    print(f"[LinkThief] {len(hits)} unique LinkedIn URLs")
    rows = build_rows(hits, formats, email_domain)
    safe = re.sub(r"[^\w.-]+", "_", business).strip("_") or "business"
    csv_path = outdir / f"linkthief_{safe}.csv"
    write_csv(rows, csv_path)
    emails_path = outdir / f"linkthief_{safe}_emails.txt"
    n = write_email_list(rows, emails_path)

    counts: dict[str, int] = {}
    for r in rows:
        counts[r.category] = counts.get(r.category, 0) + 1
    print(f"[LinkThief] categories: {counts}")
    print(f"[LinkThief] CSV: {csv_path}")
    print(f"[LinkThief] email list ({n}): {emails_path}")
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
        description="LinkThief, LinkedIn-to-email enumeration via SerpAPI "
                    "(discovery only; use only with authorization).",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--business", help="Business name exactly as it appears on "
                                      "LinkedIn (e.g. \"Acme Corp\").")
    p.add_argument("--email-domain", default="",
                   help="Corporate email domain for generated addresses "
                        "(e.g. acme.com).")
    p.add_argument("--format", dest="email_format", default=None,
                   help="Email format. Tokens: {first} {last} {f} {l}. "
                        "e.g. {f}{last}=jsmith, {first}.{last}=john.smith. "
                        "Omit to generate the common patterns for every name.")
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

    if serpapi is None:
        print("ERROR: serpapi not installed. Install with:\n"
              "    pip install serpapi", file=sys.stderr)
        return 2

    api_key = _get_api_key(args.api_key)
    if not api_key:
        print("ERROR: no SerpAPI key provided.", file=sys.stderr)
        return 2
    client = make_client(api_key)

    if args.discover_company:
        if not args.domain:
            print("ERROR: --discover-company requires --domain.", file=sys.stderr)
            return 2
        url = discover_company_url(client, args.domain, args.business or "",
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

    if args.email_format:
        formats = [args.email_format]
    else:
        formats = DEFAULT_FORMATS
        print("[LinkThief] no --format given; generating patterns: "
              + ", ".join(formats))

    process(client, args.business, args.email_domain, formats, args.out,
            max_results=args.max_results, sleep_s=args.sleep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
