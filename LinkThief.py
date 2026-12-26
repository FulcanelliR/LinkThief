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
  credential     titles, degrees or certifications removed from the name
  review         usable, but the name was uncertain (saved with a reason)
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
# Portions adapted from SirPapiSearch (https://github.com/clayhax/SirPapiSearch)
# Copyright (c) 2026 clayhax. MIT License, see THIRD_PARTY_LICENSES.
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import unquote

try:
    import serpapi
except Exception:
    serpapi = None


HONORIFICS = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "professor", "sir",
              "madam", "dame", "rev", "capt", "sgt"}

# Generational suffixes, degrees, licenses and certifications. This list only has
# to catch titles written without a comma; text after a comma is never a name.
CREDENTIALS = set("""
    jr sr ii iii iv v 2nd 3rd esq
    phd md do dds dmd dvm od jd llm llb edd psyd dnp dba dpt pharmd mba emba msc bsc
    ms ma ba bs bba mph mpa msw msn bsn med mfa meng beng
    rn np pa lpn crna aprn lcsw lmft lpc pe eit cpa cfa cfp cma cia cfe ea
    pmp capm csm cspo safe itil prince2 sixsigma lssbb lssgb shrm sphr phr
    cissp cism cisa crisc ccsp sscp cipp cipm cipt ceh chfi oscp osep oswe osed osce
    osce3 oswp osda pnpt pjpt ejpt ecppt ecpptx crto crtl crtp crte cpts cbbh cwee
    gpen gwapt gxpn gcih gcia gcfa gcfe gsec grem giac comptia ccna ccnp ccie mcse
    mcsa rhce rhcsa cka ckad cks aws azure
""".split())

# Credentials that are also real names. Letter case and position decide, and the
# row goes to review when they do not settle it.
AMBIGUOUS = {"do", "pa", "ma", "ba", "np", "pe", "ea", "med", "safe", "cia",
             "giac"}

PARTICLES = {"da", "de", "del", "della", "der", "den", "di", "do", "dos", "du", "la",
             "le", "los", "las", "van", "von", "st", "san", "santa", "el", "al",
             "bin", "ibn", "ter", "ten", "mc"}
NOT_A_PERSON = {"corp", "inc", "llc", "ltd", "gmbh", "profiles", "hiring"}

# Letters that NFKD does not split into a base letter plus an accent.
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d",
                          "Đ": "D", "ı": "i", "ß": "ss", "æ": "ae", "Æ": "Ae",
                          "œ": "oe", "Œ": "Oe", "ð": "d", "þ": "th"})
_PRONOUNS = re.compile(r"\(?\b((?:she|he|they)\s*/\s*\w+(?:\s*/\s*\w+)?)\)?", re.I)

# Patterns used when the operator does not supply --format.
DEFAULT_FORMATS = ["{first}.{last}", "{f}{last}", "{first}{last}",
                   "{first}", "{f}.{last}", "{first}{l}"]


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.translate(_LETTERS))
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
    extensions: tuple[str, ...] = ()   # short facts Google shows above the snippet
    source: str = ""                   # result source line, e.g. "1.2K+ followers"


@dataclass
class Name:
    first: str = ""
    last: str = ""
    alt_last: str = ""     # last name if the words before it are middle names
    titles: list[str] = field(default_factory=list)   # removed from the name
    doubts: list[str] = field(default_factory=list)   # each one means 'review'
    notes: list[str] = field(default_factory=list)
    rejected: str = ""     # why no name could be formed
    other_name: str = ""   # nickname or former name shown in (brackets) or "quotes"
    pronouns: str = ""

    @property
    def category(self) -> str:
        if self.rejected:
            return "rejected"
        if self.doubts or self.alt_last:
            return "review"
        if self.titles:
            return "credential"
        return "initial_trunc" if len(self.last) == 1 else "clean"

    @property
    def reason(self) -> str:
        if self.rejected:
            return self.rejected
        out = list(self.doubts)
        if self.alt_last:
            out.append("multi-word last name, may include a middle name")
        out += self.notes
        if len(self.last) == 1:
            out.append("single-letter last name")
        if self.titles:
            out.append("removed: " + ", ".join(self.titles))
        return "; ".join(out)


@dataclass
class EmailRow:
    category: str          # clean | initial_trunc | credential | review | rejected
    linkedin_url: str
    parsed_first: str = ""
    parsed_last: str = ""
    titles: str = ""
    other_name: str = ""
    pronouns: str = ""
    name_source: str = ""  # title | slug
    job_title: str = ""
    company: str = ""
    location: str = ""
    experience: str = ""
    education: str = ""
    followers: str = ""
    connections: str = ""
    public_email: str = ""  # address printed in the result itself, not generated
    headline: str = ""     # role/company text from the result title
    about: str = ""        # result snippet
    attempted_emails: str = ""
    reason: str = ""


def slug_from_url(url: str) -> str:
    """Extract the <slug> from linkedin.com/in/<slug>."""
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url, re.IGNORECASE)
    return unquote(m.group(1)) if m else ""


def _has_digit(tok: str) -> bool:
    return any(c.isdigit() for c in tok)


def _key(tok: str) -> str:
    """Comparable form of a name token: 'Ph.D.' -> 'phd', "O'Brien" -> 'obrien'."""
    return re.sub(r"[^a-z0-9-]", "", strip_accents(tok).lower()).strip("-")


def _is_credential(key: str) -> bool:
    return key in CREDENTIALS or key.split("-")[0] in CREDENTIALS - AMBIGUOUS


def name_from_tokens(tokens: list[str]) -> Name:
    """Turn name tokens (original letter case) into a classified Name.

    Honorifics come off the front. The first sure credential ends the name, so
    any number of stacked titles is removed. Uncertain calls go to 'review'.
    """
    toks = [t for t in tokens if _key(t)]
    titles: list[str] = []
    doubts: list[str] = []
    while toks and _key(toks[0]) in HONORIFICS:
        titles.append(toks.pop(0))
    if not toks:
        return Name(rejected="no name tokens", titles=titles)

    text = "".join(toks)
    mixed_case = not text.isupper() and not text.islower()
    end = len(toks)
    for i in range(1, len(toks)):
        key = _key(toks[i])
        acronym = mixed_case and len(key) > 1 and toks[i].isupper()
        if _is_credential(key):
            if key == "v" and i == 1:          # 'Jane V' is an initial
                continue
            if key in AMBIGUOUS and not acronym:
                # 'Kim Do' is a surname; 'Joao do Carmo' has a particle.
                if i < 2 or i < len(toks) - 1:
                    continue
                doubts.append(f"'{toks[i]}' may be a credential or part of the name")
                if mixed_case:
                    continue
            elif key in AMBIGUOUS and i == 1:
                continue
        elif acronym and i >= 2 and i == len(toks) - 1 and len(key) <= 5:
            doubts.append(f"removed unknown title '{toks[i]}'")
        else:
            continue
        end = i
        break
    titles += toks[end:]
    keys = [_key(t) for t in toks[:end]]

    if any(_has_digit(k) for k in keys):
        return Name(rejected="name contains digit(s) / serial", titles=titles)
    if any(k in NOT_A_PERSON for k in keys):
        return Name(rejected="looks like a business or page, not a person",
                    titles=titles)
    if len(keys) < 2:
        return Name(rejected="insufficient name tokens after cleanup", titles=titles)

    first = keys[0]
    middle = [k for k in keys[1:-1] if len(k) > 1]    # middle initials dropped
    last = " ".join(middle + [keys[-1]])
    alt_last = ""
    if middle and middle[0] not in PARTICLES:
        alt_last = keys[-1]
        if middle[-1] in PARTICLES:
            start = next(i for i, k in enumerate(middle) if k in PARTICLES)
            alt_last = " ".join(middle[start:] + [keys[-1]])
    if len(first) == 1:
        doubts.append("single-letter first name")
    return Name(first, last, alt_last, titles, doubts)


def classify_slug(slug: str) -> Name:
    """Classify a LinkedIn URL slug."""
    if not slug:
        return Name(rejected="empty slug")
    tokens = [t for t in slug.lower().strip().split("-") if t]
    if len(tokens) > 2 and _has_digit(tokens[-1]) and tokens[-1] not in CREDENTIALS:
        tokens = tokens[:-1]                          # LinkedIn serial
    return name_from_tokens(tokens)


def classify_name(name: str) -> Name:
    """Classify a display name such as 'Dr. Jane (Janie) Smith, MD, PhD'."""
    name = name.translate(str.maketrans("’‘“”，", "''\"\","))
    if re.search(r"'s\s+(post|activity)\b", name, re.I):
        return Name(rejected="result is a post, not a profile")
    pronouns = ""
    if m := _PRONOUNS.search(name):
        pronouns = m.group(1)
        name = name[:m.start()] + " " + name[m.end():]
    base, _, after = name.partition(",")
    after = re.sub(r"(\.\.\.|…)\s*$", "", after).strip(" ,")

    titles: list[str] = []
    others: list[str] = []

    def take(m: re.Match) -> str:
        inner = next(g for g in m.groups() if g is not None).strip()
        is_title = any(_is_credential(_key(t)) for t in re.split(r"[\s,/]+", inner))
        if inner:
            (titles if is_title else others).append(inner)
        return " "

    base = re.sub(r"\(([^)]*)\)|\"([^\"]*)\"|(?<!\w)'([^']+)'(?!\w)", take, base)
    base = re.sub(r"\bPh\.?\s+D\b\.?", "PhD", base, flags=re.I)
    base = re.sub(r"\.(?=[^\W\d_]{3})", ". ", base)     # 'J.Smith' -> 'J. Smith'
    truncated = bool(re.search(r"(\.\.\.|…)\s*$", base))
    tokens = base.replace("/", " ").split()

    reversed_name = False
    if len(tokens) == 1 and after:                    # 'Smith, John'
        given = [t for t in re.split(r"[\s,]+", after) if t]
        if given and not _is_credential(_key(given[0])):
            tokens, after, reversed_name = [given[0], *tokens, *given[1:]], "", True

    result = name_from_tokens(tokens)
    result.titles += titles + [t.strip() for t in after.split(",") if t.strip()]
    result.other_name, result.pronouns = "; ".join(others), pronouns
    if reversed_name:
        result.doubts.append("read as 'Last, First'")
    if truncated:
        result.doubts.append("name cut off by Google")
    return result


def parse_title(title: str) -> tuple[str, str]:
    """Split a LinkedIn result title into (name, headline).

    Titles look like 'First Last - Role - Company | LinkedIn'. Returns the name
    segment and the remaining role/company text (may be empty).
    """
    if not title:
        return ("", "")
    head = re.split(r"\s*[|·]\s*", title)[0].strip()  # drop '| LinkedIn' tail
    head = re.sub(r"^\(\d+\)\s*", "", head)                # drop '(3)' notif count
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", head) if p.strip()]
    if not parts:
        return ("", "")
    return (parts[0], " - ".join(parts[1:]))


def _same_company(a: str, b: str) -> bool:
    a, b = (re.sub(r"[^a-z0-9]", "", strip_accents(x).lower()) for x in (a, b))
    return bool(a and b) and (a in b or b in a)


def profile_details(hit: Hit, headline: str, business: str) -> dict[str, str]:
    """Pull the profile facts Google prints in a result into named fields.

    Only labelled or clearly positioned text is used. Anything unclear is left
    blank; the full text is still in the headline and about columns.
    """
    facts = [p.strip() for e in hit.extensions for p in e.split(" · ") if p.strip()]
    text = " · ".join([hit.source, *facts, hit.snippet])
    out: dict[str, str] = {}
    for label in ("Experience", "Education", "Location"):
        if m := re.search(rf"\b{label}:\s*([^\s·.…][^·]*)", text):
            value = m.group(1).strip()
            # Keep the '...' on text Google cut short, so it does not look whole.
            out[label.lower()] = (value if re.search(r"(\.\.\.|…)$", value)
                                  else value.rstrip(" ."))
    for label in ("followers", "connections"):
        if m := re.search(rf"(\d[\d.,]*[KM]?\+?)\s+{label}\b", text, re.I):
            out[label] = m.group(1)
    if m := re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text):
        out["public_email"] = m.group(0)

    # Google's line above the snippet: 'Location · Role · Company', role optional.
    line = [p for p in facts
            if ":" not in p and not re.search(r"\b(followers|connections)\b", p, re.I)]
    if len(line) in (2, 3):
        out["location"] = line[0]
        out["company"] = line[-1]
        if len(line) == 3:
            out["job_title"] = line[1]

    cut_off = bool(re.search(r"(\.\.\.|…)$", headline))
    clean = headline.rstrip(" .…")
    if clean.endswith(" at"):                         # 'Role at ...'
        role, company = clean[:-3], ""
    elif " at " in clean:
        role, company = clean.rsplit(" at ", 1)
    elif " - " in clean:
        role, company = clean.rsplit(" - ", 1)
    elif _same_company(clean, business):
        role, company = "", clean
    else:
        role, company = "", ""                        # role or company? unknown
    if role:
        out.setdefault("job_title", role)
    if company and not cut_off:
        out.setdefault("company", company)
    return out


def build_rows(hits: list[Hit], formats: list[str], email_domain: str,
               business: str = "") -> list[EmailRow]:
    rows: list[EmailRow] = []
    for h in hits:
        raw_name, headline = parse_title(h.title)
        name = classify_name(raw_name) if raw_name else Name(rejected="no name in title")
        by_slug = classify_slug(slug_from_url(h.url))
        source = "title" if raw_name else ""
        if name.category == "rejected" and by_slug.category != "rejected":
            by_slug.other_name, by_slug.pronouns = name.other_name, name.pronouns
            name, source = by_slug, "slug"
        elif name.alt_last and (by_slug.first, by_slug.last) == (name.first,
                                                                 name.alt_last):
            # The profile URL settles which word is the middle name.
            name.last, name.alt_last = name.alt_last, ""
            name.notes.append("middle name dropped, profile URL agrees")
        row = EmailRow(category=name.category, linkedin_url=h.url,
                       parsed_first=name.first, parsed_last=name.last,
                       titles="; ".join(name.titles), other_name=name.other_name,
                       pronouns=name.pronouns, name_source=source,
                       headline=headline, about=h.snippet, reason=name.reason,
                       **profile_details(h, headline, business))
        if name.category != "rejected":
            emails = [e for last in (name.last, name.alt_last) if last
                      for e in emails_for(formats, name.first, last, email_domain)]
            row.attempted_emails = ";".join(dict.fromkeys(emails))
        rows.append(row)
    return rows


CSV_COLUMNS = [f.name for f in fields(EmailRow)]

_CAT_ORDER = {"clean": 0, "initial_trunc": 1, "credential": 2, "review": 3,
              "rejected": 4}


def _csv_safe(value: str) -> str:
    """Keep a spreadsheet from running search-result text as a formula."""
    return "'" + value if value.startswith(("=", "+", "-", "@")) else value


def write_csv(rows: list[EmailRow], csv_path: Path) -> None:
    ordered = sorted(rows, key=lambda r: (_CAT_ORDER.get(r.category, 9),
                                          r.parsed_last, r.parsed_first,
                                          r.linkedin_url))
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in ordered:
            w.writerow({k: _csv_safe(getattr(r, k)) for k in CSV_COLUMNS})


def write_email_list(rows: list[EmailRow], path: Path) -> int:
    """Write every generated address once: main list first, review rows below."""
    main: set[str] = set()
    review: set[str] = set()
    for r in rows:
        (review if r.category == "review" else main).update(
            e for e in r.attempted_emails.split(";") if e)
    emails = sorted(main) + sorted(review - main)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(e + "\n" for e in emails)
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


def hit_from_result(r: dict) -> Hit:
    """Build a Hit from one SerpAPI organic result."""
    rich = r.get("rich_snippet") or {}
    ext = [str(e) for part in ("top", "bottom")
           for e in (rich.get(part) or {}).get("extensions") or []]
    return Hit(url=(r.get("link") or "").strip(),
               title=(r.get("title") or "").strip(),
               snippet=(r.get("snippet") or "").strip(),
               extensions=tuple(ext),
               source=f"{r.get('source') or ''} · {r.get('displayed_link') or ''}")


def linkedin_search(client, business: str, max_results: int, sleep_s: float,
                    raw: list[dict] | None = None,
                    country: str = "us") -> list[Hit]:
    """Return unique linkedin.com/in/ hits for a business.

    Each kept result is also appended, unmodified, to raw when it is given.
    """
    query = f'site:linkedin.com/in "{business}"'
    seen: set[str] = set()
    hits: list[Hit] = []
    for start in range(0, max_results, 10):
        print(f"[+] (linkedin) offset {start}")
        # Without hl/gl, SerpAPI may answer from any country in any language.
        params = {"engine": "google", "q": query, "start": start, "num": 10,
                  "hl": "en", "gl": country}
        results = search_with_backoff(client, params)
        organic = results.get("organic_results", []) if hasattr(results, "get") else []
        if not organic:
            break
        for r in organic:
            link = (r.get("link") or "").strip()
            if "linkedin.com/in/" in link and link not in seen:
                seen.add(link)
                hits.append(hit_from_result(r))
                if raw is not None:
                    raw.append(r)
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
            outdir, max_results: int = 300, sleep_s: float = 1.0,
            country: str = "us") -> Path:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    raw: list[dict] = []
    hits = linkedin_search(client, business, max_results, sleep_s, raw,
                           country)
    print(f"[LinkThief] {len(hits)} unique LinkedIn URLs")
    rows = build_rows(hits, formats, email_domain, business)
    safe = re.sub(r"[^\w.-]+", "_", business).strip("_") or "business"
    csv_path = outdir / f"linkthief_{safe}.csv"
    write_csv(rows, csv_path)
    emails_path = outdir / f"linkthief_{safe}_emails.txt"
    n = write_email_list(rows, emails_path)

    raw_path = outdir / f"linkthief_{safe}_raw.json"
    raw_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False),
                        encoding="utf-8")

    counts: dict[str, int] = {}
    for r in rows:
        counts[r.category] = counts.get(r.category, 0) + 1
    print(f"[LinkThief] categories: {counts}")
    print(f"[LinkThief] CSV: {csv_path}")
    print(f"[LinkThief] email list ({n}): {emails_path}")
    print(f"[LinkThief] raw results: {raw_path}")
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
    p.add_argument("--country", default="us",
                   help="Two-letter country to search from (default: us).")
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
            max_results=args.max_results, sleep_s=args.sleep,
            country=args.country)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
