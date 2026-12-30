#!/usr/bin/env python3
# nemini confidite
"""
LinkThief, LinkedIn-to-email enumeration via public search (multi-provider).

Given a business name, LinkThief searches public LinkedIn profile results
(site:linkedin.com/in "<business>") through SerpAPI, reads the name, role and
summary that LinkedIn exposes in each search result, and generates candidate
corporate email addresses.

Every result is written to a CSV, tagged by category, so the operator can audit
what was kept, altered, or rejected (nothing is dropped silently). A plain spray
list of every generated address is written alongside it.

Categories:
  clean          first-last
  obfuscated     first-l (surname deliberately hidden; recovered candidates listed)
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
    python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com \
        --format "{f}{last}" --out ./results

    # omit --format to generate the common patterns for every name:
    python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com

    # discover the company page from a domain:
    python3 LinkThief.py --discover-company --domain full-lab.com

Author: Fulcanelli Rosetta
License: GNU Affero General Public License v3.0 (AGPL-3.0). See LICENSE.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import oracle as orc
import azoth
import dossier as _dossier

try:
    import serpapi
except Exception:
    serpapi = None


# ---------------------------------------------------------------------------
# Name-parser lexicon. The word-lists below live in name_lexicon.json beside this
# module (one editable file, loaded once); the operator extends them there without
# touching code. Each key drives a distinct step -- the rationale that used to sit
# inline is kept here:
#   front_title   -- front titles stripped before the name (mr/dr/prof/rev, plus
#                  operator-confirmed military & police rank abbreviations; the
#                  spelled-out collision words Major/Chief/Marshal are left out).
#   credential  -- post-nominal degrees/licenses/certs trimmed off the END;
#                  DISTINCTIVE issuer codes only (GIAC/ISC2/ISACA/OffSec/EC-Council/
#                  Cisco/PMI/CompTIA). Short, word-colliding ones ride in `ambiguous`,
#                  and the CompTIA "+" family is caught by the raw-token '+' rule.
#   ambiguous   -- credentials that are also real names/words (do/pa/ma/as/aa/rn...);
#                  letter-case + position decide, else the row goes to review.
#   particle    -- nobiliary/patronymic/toponymic surname prefixes (de / van der /
#                  de la / von und zu...) in the _key() form; the leading token of a
#                  multi-word prefix sweeps the whole run into the surname.
#   particle_distinctive -- low-collision particles that bind in ANY case so a
#                  title-cased "Van Der Berg" still parses; the rest count only when
#                  lowercase inside a mixed-case name (de=DE / al=AL state tags).
#   not_a_person -- org/agency acronyms marking a result as not a person; DISTINCTIVE
#                  only -- doe/dot/va/ice/cia/sec/ed/dea/cisa are excluded (they
#                  collide with real names, words or credential codes).
#   conjunction -- surname-joining y/e/i ("Garcia y Lopez"); gated lowercase and
#                  flanked by name words so a middle initial "I." is never mistaken.
# A missing/unreadable file yields empty sets (the step becomes a no-op) rather than
# raising -- the same graceful-degradation stance azoth takes for its name lists.
# ---------------------------------------------------------------------------
_LEXICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "name_lexicon.json")


def _load_lexicon(path=_LEXICON_PATH):
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        raw = {}
    keys = ("front_title", "credential", "ambiguous", "particle",
            "particle_distinctive", "not_a_person", "conjunction")
    return {k: frozenset(raw.get(k, ())) for k in keys}


_LEX = _load_lexicon()
FRONT_TITLES = _LEX["front_title"]
CREDENTIALS = _LEX["credential"]
AMBIGUOUS = _LEX["ambiguous"]
PARTICLES = _LEX["particle"]
PARTICLES_DISTINCTIVE = _LEX["particle_distinctive"]
NOT_A_PERSON = _LEX["not_a_person"]
CONJUNCTIONS = _LEX["conjunction"]

# Letters that NFKD does not split into a base letter plus an accent.
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d",
                          "Đ": "D", "ı": "i", "ß": "ss", "æ": "ae", "Æ": "Ae",
                          "œ": "oe", "Œ": "Oe", "ð": "d", "þ": "th"})
_PRONOUNS = re.compile(r"\(?\b((?:she|he|they)\s*/\s*\w+(?:\s*/\s*\w+)?)\)?", re.I)

# Patterns used when the operator does not supply --format.
DEFAULT_FORMATS = ["{first}.{last}", "{f}{last}", "{first}{last}",
                   "{first}", "{f}.{last}", "{first}{l}"]


def purify_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.translate(_LETTERS))
                   if not unicodedata.combining(c))


def purify_for_email(s: str) -> str:
    s = purify_accents(s).lower()
    for ch in (" ", "'", "-", "."):
        s = s.replace(ch, "")
    return re.sub(r"[^a-z0-9]", "", s)


def cast_email(fmt: str, first: str, last: str, email_domain: str) -> str:
    """Render one email from a format string. Tokens: {first} {last} {f} {l}."""
    f, l = purify_for_email(first), purify_for_email(last)
    mapping = {"first": f, "last": l, "f": f[:1], "l": l[:1]}
    out = fmt
    for k, v in mapping.items():
        out = out.replace("{" + k + "}", v)
    if "@" not in out:
        out += "@" + email_domain.strip()
    return out


def coagula_emails(formats: list[str], first: str, last: str,
               email_domain: str) -> list[str]:
    """Render every format for one name, de-duplicated, order preserved."""
    out: list[str] = []
    seen: set[str] = set()
    for fmt in formats:
        try:
            e = cast_email(fmt, first, last, email_domain)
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
    thumbnail: str = ""                # profile-photo URL when the provider exposes one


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
        if self.doubts:
            return "review"
        if self.titles:
            return "credential"
        return "obfuscated" if len(self.last) == 1 else "clean"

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
    category: str          # clean | obfuscated | credential | review | rejected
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
    alt_emails: str = ""       # tagged, unverified: middle-name / title-slug divergence
    name_candidates: str = ""  # obfuscated rows: ranked recovered surname guesses + emails
    raw_title: str = ""        # verbatim SERP title, so every row stays traceable
    reason: str = ""


def distill_slug(url: str) -> str:
    """Extract the <slug> from linkedin.com/in/<slug>."""
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url, re.IGNORECASE)
    return unquote(m.group(1)) if m else ""


def _canon_profile_key(url: str) -> str:
    """Dedup key for a profile URL: the /in/ slug normalized to one form
    (percent-decoded, accents/punctuation stripped, lowercased) so the same person
    reached two ways -- an encoded vs a decoded slug (o%e2%80%99keefe vs o'keefe) --
    collapses to one row instead of escaping the de-duplication."""
    m = re.search(r"/in/([^/?#]+)", url, re.I)
    return azoth._norm(unquote(m.group(1))) if m else url


# --- Canonical profile-URL recovery (provenance + de-duplication only) --------
# Identity always comes from the result title; a recovered URL only de-duplicates
# rows and cross-checks the parsed name. A row is NEVER dropped merely because no
# URL could be recovered. Offline and deterministic unless the caller opts in to
# a single network follow for an opaque redirect.

PROFILE_URL = re.compile(r"https?://(?:[\w-]+\.)*linkedin\.com/in/[^/?#\s&]+", re.I)


def _profile_in(text: str) -> str:
    """First canonical /in/ URL inside text (percent-encoding undone), or ''."""
    if not text:
        return ""
    m = PROFILE_URL.search(unquote(text))
    return m.group(0) if m else ""


def _profile_from_crumb(displayed: str) -> str:
    """Rebuild a profile URL from a displayed breadcrumb such as
    'uk.linkedin.com > in > jane-smith'. Re-inserts '/in/' when the crumb omits
    it, and keeps any country subdomain."""
    if not displayed or "linkedin.com" not in displayed.lower():
        return ""
    crumb = displayed.replace("\u203a", "/").replace(" ", "").rstrip(".\u2026")
    crumb = re.sub(r"^https?://", "", crumb, flags=re.I)
    cut = crumb.lower().index("linkedin.com")
    host = crumb[:cut] + "linkedin.com"
    rest = crumb[cut + len("linkedin.com"):]
    if not rest.strip("/"):
        return ""
    path = rest if rest.lower().startswith("/in/") else "/in/" + rest.lstrip("/")
    return _profile_in("https://" + host + path)


def revive_profile_url(result: dict, *, resolve: bool = False,
                        session=None) -> str:
    """Recover a canonical https://<host>/in/<slug> URL from one search result.

    Cheap-to-expensive ladder, first hit wins:
      1. the target is in a URL field directly, or percent-encoded inside it;
      2. the field is a redirect wrapper and the target is a query parameter;
      3. the displayed breadcrumb can be rebuilt into a profile URL.
    A single network redirect is followed only when resolve=True with a session,
    for opaque wrappers that carry no decodable target. Returns '' on failure; the
    caller keeps the row on the title-derived name.
    """
    wrapper = ""
    for key in ("link", "redirect_link", "about_page_link"):
        raw = (result.get(key) or "").strip()
        if not raw:
            continue
        wrapper = wrapper or raw
        if hit := _profile_in(raw):                                    # 1
            return hit
        for values in parse_qs(urlparse(raw).query).values():          # 2
            for value in values:
                if hit := _profile_in(value):
                    return hit
    if hit := _profile_from_crumb(result.get("displayed_link") or ""):  # 3
        return hit
    if resolve and session and wrapper:                                # 4 opt-in
        try:
            return _profile_in(session.get(wrapper, timeout=10,
                                           allow_redirects=True).url)
        except Exception:  # noqa: BLE001
            return ""
    return ""                                                          # 5


def _has_digit(tok: str) -> bool:
    return any(c.isdigit() for c in tok)


def _key(tok: str) -> str:
    """Comparable form of a name token: 'Ph.D.' -> 'phd', "O'Brien" -> 'obrien'."""
    return re.sub(r"[^a-z0-9-]", "", purify_accents(tok).lower()).strip("-")


def _is_credential(key: str) -> bool:
    return key in CREDENTIALS or key.split("-")[0] in CREDENTIALS - AMBIGUOUS


def _conjunction_fold(keys: list[str], toks: list[str]) -> int | None:
    """Index of a surname-joining conjunction (Spanish 'y', Portuguese 'e', Catalan
    'i') that links two family names, else None. It must be lowercase in the raw
    token (so an uppercase middle initial 'I.' is never taken for it) and flanked by
    multi-letter name words on both sides -- 'Jose Garcia y Lopez'."""
    for j in range(1, len(keys) - 1):
        if (keys[j] in CONJUNCTIONS and len(keys[j - 1]) > 1 and len(keys[j + 1]) > 1
                and toks[j] == toks[j].lower()):
            return j
    return None


def _apos_prefix(orig: str) -> bool:
    """A surname prefix recognised by its apostrophe, BEFORE _key() strips it: the
    elisions d'/l'/o'/dell' (prefix + apostrophe) and the Dutch 's/'t (apostrophe +
    letter). These bind to the following surname, but _key() reduces them to a bare
    letter and they get dropped as initials -- so detect them on the raw token.
    A self-contained apostrophe surname like O'Brien is one whole token, not one of
    these bare prefixes, so it is unaffected."""
    o = (orig or "").strip().lower().replace("\u2019", "'")
    return o in {"d'", "l'", "o'", "dell'", "'s", "'t"}


def _leads_surname(key: str, orig: str, mixed_case: bool) -> bool:
    """True if this leading middle token is a surname prefix that binds the rest of
    the name into the surname -- ONE filter over two member kinds: bare word
    particles (de/van/von/della/mac...) and apostrophe elisions (d'/'t...). An
    apostrophe form is taken on the raw token regardless of case. A distinctive
    particle (van, von, della, mac, abu, ...) matches in any case. A short /
    ambiguous one (de, di, la, do, ...) counts only when it is lowercase in a
    mixed-case name (the convention, 'Oscar de la Renta'); when the name gives no
    case signal (all one case) the whole set is honored, as the flat check did."""
    if _apos_prefix(orig):
        return True
    if key not in PARTICLES:
        return False
    if key in PARTICLES_DISTINCTIVE or not mixed_case:
        return True
    return orig == orig.lower()


def solve_name(tokens: list[str]) -> Name:
    """Turn name tokens (original letter case) into a classified Name.

    Front titles come off the front. The first sure credential ends the name, so
    any number of stacked titles is removed. Uncertain calls go to 'review'.
    """
    toks = [t for t in tokens if _key(t)]
    titles: list[str] = []
    doubts: list[str] = []
    while toks and _key(toks[0]) in FRONT_TITLES:
        titles.append(toks.pop(0))
    if not toks:
        return Name(rejected="no name tokens", titles=titles)

    text = "".join(toks)
    mixed_case = not text.isupper() and not text.islower()
    end = len(toks)
    for i in range(1, len(toks)):
        key = _key(toks[i])
        acronym = mixed_case and len(key) > 1 and toks[i].isupper()
        if toks[i].rstrip().endswith("+"):   # CompTIA-style cert (Security+, A+): the + disambiguates
            end = i
            break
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
    # middle tokens paired with their original case; single-letter initials are
    # dropped UNLESS the raw token is an apostrophe prefix ('t, d') that _key()
    # would otherwise shrink to a bare letter and lose.
    mids = [(keys[i], toks[i]) for i in range(1, len(keys) - 1)
            if len(keys[i]) > 1 or _apos_prefix(toks[i])]
    middle = [k for k, _ in mids]
    conj = _conjunction_fold(keys, toks)
    if conj is not None:
        # a conjunction joins two surnames: 'Jose Garcia y Lopez' -> 'garcia y lopez'
        last = " ".join(keys[1:])
        alt_last = ""
    elif mids and _leads_surname(mids[0][0], mids[0][1], mixed_case):
        # a leading particle belongs to the surname: 'Joao de Carmo' -> 'de carmo'
        last = " ".join(middle + [keys[-1]])
        alt_last = ""
        # no-name-left guard: a fold must leave a real surname word behind; if the
        # result is ONLY particles ('Maria de la' with no surname) it misfired.
        if not [w for w in last.split() if len(w) > 1 and w not in PARTICLES]:
            doubts.append("no surname left after removing name particles")
    elif middle:
        # genuine middle name(s): the PRIMARY is the outer two (first + last); the
        # middle-inclusive form is kept as a tagged alternate, not a review doubt
        last = keys[-1]
        alt_last = " ".join(middle + [keys[-1]])
    else:
        last = keys[-1]
        alt_last = ""
    if len(first) == 1:
        doubts.append("single-letter first name")
    return Name(first, last, alt_last, titles, doubts)


def assay_slug(slug: str) -> Name:
    """Classify a LinkedIn URL slug."""
    if not slug:
        return Name(rejected="empty slug")
    tokens = [t for t in slug.lower().strip().split("-") if t]
    if len(tokens) > 2 and _has_digit(tokens[-1]) and tokens[-1] not in CREDENTIALS:
        tokens = tokens[:-1]                          # LinkedIn serial
    return solve_name(tokens)


def _slug_id_kind(slug: str) -> str:
    """Informational label for a hyphenated slug's trailing public-ID shape. A short
    pure-digit tail ('-2') is a human disambiguator, so the handle is a real custom
    URL; a long mixed-alphanumeric tail ('-34sd213g') is LinkedIn's auto-generated
    public ID, set when the user chose NO custom URL. Neither changes name recovery
    -- it is a confidence hint for the operator. Empty when the shape is unclear."""
    s = (slug or "").rstrip("/").lower()
    if "-" not in s:
        return ""
    tail = s.split("-")[-1]
    if tail.isdigit() and len(tail) <= 3:
        return "slug disambiguator digit (custom handle)"
    if (len(tail) >= 5 and any(c.isdigit() for c in tail)
            and any(c.isalpha() for c in tail)):
        return "slug auto-generated id (no custom URL)"
    return ""


def assay_name(name: str) -> Name:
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

    result = solve_name(tokens)
    result.titles += titles + [t.strip() for t in after.split(",") if t.strip()]
    result.other_name, result.pronouns = "; ".join(others), pronouns
    if reversed_name:
        result.doubts.append("read as 'Last, First'")
    if truncated:
        result.doubts.append("name cut off by Google")
    return result


def solve_title(title: str) -> tuple[str, str]:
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
    a, b = (re.sub(r"[^a-z0-9]", "", purify_accents(x).lower()) for x in (a, b))
    return bool(a and b) and (a in b or b in a)


def distill_profile(hit: Hit, headline: str, business: str) -> dict[str, str]:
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


def coagula_rows(hits: list[Hit], formats: list[str], email_domain: str,
               business: str = "") -> list[EmailRow]:
    rows: list[EmailRow] = []
    for h in hits:
        raw_name, headline = solve_title(h.title)
        name = assay_name(raw_name) if raw_name else Name(rejected="no name in title")
        by_slug = assay_slug(distill_slug(h.url))
        source = "title" if raw_name else ""
        if name.category == "rejected" and by_slug.category != "rejected":
            by_slug.other_name, by_slug.pronouns = name.other_name, name.pronouns
            name, source = by_slug, "slug"
        elif name.alt_last and (by_slug.first, by_slug.last) == (name.first,
                                                                 name.alt_last):
            # The profile URL settles which word is the middle name.
            name.last, name.alt_last = name.alt_last, ""
            name.notes.append("middle name dropped, profile URL agrees")
        elif (source == "title" and by_slug.category != "rejected"
              and not name.alt_last
              and (by_slug.first, by_slug.last) != (name.first, name.last)):
            # The title and the URL slug name two different people; do not trust
            # the title blindly (catches reversed 'Last, First' and cut-off names).
            name.doubts.append("title/slug name mismatch")
        id_note = _slug_id_kind(distill_slug(h.url))
        if id_note:
            name.notes.append(id_note)
        row = EmailRow(category=name.category, linkedin_url=h.url,
                       parsed_first=name.first, parsed_last=name.last,
                       titles="; ".join(name.titles), other_name=name.other_name,
                       pronouns=name.pronouns, name_source=source,
                       headline=headline, about=h.snippet, reason=name.reason,
                       raw_title=h.title,
                       **distill_profile(h, headline, business))
        if name.category != "rejected":
            if name.last:
                row.attempted_emails = ";".join(dict.fromkeys(
                    coagula_emails(formats, name.first, name.last, email_domain)))
            alts: list[str] = []
            # middle-inclusive surname (the outer-two primary leaves this secondary)
            if name.alt_last and name.alt_last != name.last:
                alts += coagula_emails(formats, name.first, name.alt_last, email_domain)
            # the slug names a different (often legal) name than the title
            if (source == "title" and by_slug.category != "rejected"
                    and by_slug.last and len(by_slug.last) > 1
                    and (by_slug.first, by_slug.last) != (name.first, name.last)):
                alts += coagula_emails(formats, by_slug.first, by_slug.last, email_domain)
            row.alt_emails = ";".join(dict.fromkeys(e for e in alts if e))
            if name.category == "obfuscated":
                cands = azoth.revive_candidates(
                    name.first, distill_slug(h.url),
                    surnames=azoth.imbibe_name_dict("surname"),
                    firstnames=azoth.imbibe_name_dict("first"),
                    credentials=CREDENTIALS)
                blocks = []
                for c in cands:
                    ce = coagula_emails(formats, c.first, c.surname, email_domain)
                    blocks.append(f"{c.first} {c.surname} ({c.confidence}) -> "
                                  + ", ".join(ce))
                row.name_candidates = " | ".join(blocks)
        rows.append(row)
    # De-duplicate on the canonical URL when present, else on name + company, so
    # the same person surfacing under two result URLs collapses to one row.
    out: list[EmailRow] = []
    seen_keys: set = set()
    for r in rows:
        key = (_canon_profile_key(r.linkedin_url) if "/in/" in r.linkedin_url
               else (r.parsed_first, r.parsed_last, r.company))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        out.append(r)
    return out


CSV_COLUMNS = [f.name for f in fields(EmailRow)]

_CAT_ORDER = {"clean": 0, "obfuscated": 1, "credential": 2, "review": 3,
              "rejected": 4}


def _csv_safe(value: str) -> str:
    """Keep a spreadsheet from running search-result text as a formula."""
    return "'" + value if value.startswith(("=", "+", "-", "@")) else value


def fix_csv(rows: list[EmailRow], csv_path: Path) -> None:
    ordered = sorted(rows, key=lambda r: (_CAT_ORDER.get(r.category, 9),
                                          r.parsed_last, r.parsed_first,
                                          r.linkedin_url))
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in ordered:
            w.writerow({k: _csv_safe(getattr(r, k)) for k in CSV_COLUMNS})


def fix_email_list(rows: list[EmailRow], path: Path) -> int:
    """Write every generated address once: main list (primary names) first, review
    rows below, then tagged-unverified alternates, then a clearly-marked block of
    obfuscated-profile surname candidates (names + emails) for manual verification.
    The obfuscated candidates are a separate commented section, never mixed into the
    live list -- the surname is a guess and must not be auto-sent."""
    ignite: set[str] = set()
    review: set[str] = set()
    alt: set[str] = set()
    for r in rows:
        (review if r.category == "review" else ignite).update(
            e for e in r.attempted_emails.split(";") if e)
        alt.update(e for e in r.alt_emails.split(";") if e)
    emails = sorted(ignite) + sorted(review - ignite)
    alt_only = sorted(alt - ignite - review)
    obf = [r for r in rows if r.name_candidates]
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(e + "\n" for e in emails)
        if alt_only:
            f.write("\n# alternate candidates (unverified: middle-name or "
                    "title-vs-slug divergence)\n")
            f.writelines(e + "\n" for e in alt_only)
        if obf:
            f.write("\n# obfuscated profiles -- recovered surname candidates "
                    "(UNVERIFIED, ranked high->low; confirm by eye before use, "
                    "do NOT auto-send a guessed surname)\n")
            for r in obf:
                f.write(f"#   {r.raw_title or r.linkedin_url}\n")
                f.write(f"#     {r.name_candidates}\n")
    return len(emails)


def forge_client(api_key: str):
    return serpapi.Client(api_key=api_key) if serpapi is not None else None


def divine_with_backoff(client, params: dict, max_retries: int = 4) -> dict:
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


def distill_ore(r: dict) -> Hit:
    """Build a Hit from one SerpAPI organic result."""
    rich = r.get("rich_snippet") or {}
    ext = [str(e) for part in ("top", "bottom")
           for e in (rich.get(part) or {}).get("extensions") or []]
    return Hit(url=revive_profile_url(r) or (r.get("link") or "").strip(),
               title=(r.get("title") or "").strip(),
               snippet=(r.get("snippet") or "").strip(),
               extensions=tuple(ext),
               source=f"{r.get('source') or ''} · {r.get('displayed_link') or ''}",
               thumbnail=(r.get("thumbnail") or "").strip())


def divine_linkedin(client, business: str, max_results: int,
                    sleep_s: float | None = None, raw: list[dict] | None = None,
                    country: str = "us") -> list[Hit]:
    """Return unique linkedin.com/in/ hits for a business.

    Each kept result is also appended, unmodified, to raw when it is given.
    """
    query = f'site:linkedin.com/in "{business}"'
    seen: set[str] = set()
    hits: list[Hit] = []
    # max_results <= 0 means NO cap: page until the provider's empty page
    # (below) ends it; a high backstop guards against a runaway generator.
    for start in range(0, max_results if max_results > 0 else 100000, 10):
        print(f"[+] (linkedin) offset {start}")
        # Without hl/gl, SerpAPI may answer from any country in any language.
        params = {"engine": "google", "q": query, "start": start, "num": 10,
                  "hl": "en", "gl": country}
        results = divine_with_backoff(client, params)
        organic = results.get("organic_results", []) if hasattr(results, "get") else []
        if not organic:
            break
        for r in organic:
            hit = distill_ore(r)
            if "linkedin.com/in/" in hit.url and hit.url not in seen:
                seen.add(hit.url)
                hits.append(hit)
                if raw is not None:
                    raw.append(r)
        # Pace between result pages. A flat cadence is a bot tell, so when the
        # operator does not pin --sleep, draw each gap from a narrow range whose
        # bounds are seeded by the alchemical primes 7 and 3 (0.737 to 1.373) and
        # quantized to 3 decimals.
        time.sleep(sleep_s if sleep_s is not None
                   else round(random.uniform(0.737, 1.373), 3))
    return hits


def glean_via_seam(business: str, cfg, max_results: int = 100,
                   all_engines: bool = False) -> list[Hit]:
    """Discovery through the shared provider seam. Identity still comes from the
    title; the profile 'extensions' SerpAPI exposes are not available here, so
    profile_details is thinner on this path. URL recovery canonicalizes each link,
    and results are deduped by canonical profile URL.

    By default one provider answers (first usable by key, with fallback). With
    all_engines=True the query fans out to EVERY keyed provider and the results are
    merged, so overlap across engines is collapsed by the same dedup."""
    query = f'site:linkedin.com/in "{business}"'
    cap = max_results if max_results > 0 else 1000
    seen: set[str] = set()
    hits: list[Hit] = []
    passes = cfg.available() if all_engines else [None]
    for provider in passes:
        try:
            results = orc.divine(query, cfg, max_results=cap,
                                 provider=(provider or ""))
        except Exception:  # noqa: BLE001 - one dead engine must not sink the fan-out
            results = []
        for res in results:
            link = (res.get("link") or "").strip()
            canon = revive_profile_url({"link": link}) or link
            if "linkedin.com/in/" in canon and canon not in seen:
                seen.add(canon)
                hits.append(Hit(url=canon, title=res.get("title", ""),
                                snippet=res.get("snippet", "")))
    return hits


def unveil_company_url(client, domain: str, business: str = "",
                         assume_yes: bool = False) -> str:
    """Discover the linkedin.com/company page URL from a domain, with a prompt."""
    if client is None:
        print("[LinkThief] serpapi not installed (pip install serpapi)")
        return ""
    query = f"{business} {domain} linkedin.com".strip() if business \
        else f"{domain} linkedin.com"
    results = divine_with_backoff(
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


_PIC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")


def _fetch_bytes(url: str, timeout: float = 15.0) -> "bytes | None":
    """Best-effort byte download for a profile thumbnail (stdlib urllib)."""
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _PIC_UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(5_000_000)
    except Exception:  # noqa: BLE001
        return None


def transmute(client, business: str, email_domain: str, formats: list[str],
            outdir, max_results: int = 0, sleep_s: float | None = None,
            country: str = "us", provider_cfg=None,
            dossier: bool = False, seam_cfg=None,
            all_engines: bool = False) -> Path:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    raw: list[dict] = []
    if client is not None:
        hits = divine_linkedin(client, business, max_results, sleep_s, raw, country)
    else:
        hits = glean_via_seam(business, provider_cfg, max_results,
                              all_engines=all_engines)
    print(f"[LinkThief] {len(hits)} unique LinkedIn URLs")
    rows = coagula_rows(hits, formats, email_domain, business)
    safe = re.sub(r"[^\w.-]+", "_", business).strip("_") or "business"
    csv_path = outdir / f"linkthief_{safe}.csv"
    fix_csv(rows, csv_path)
    emails_path = outdir / f"linkthief_{safe}_emails.txt"
    n = fix_email_list(rows, emails_path)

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

    if dossier:
        # best-effort picture for everyone; deep OSINT only for high-rank titles
        cfg_for_osint = seam_cfg if seam_cfg is not None else provider_cfg
        url_thumb = {h.url: h.thumbnail for h in hits if getattr(h, 'thumbnail', '')}
        pics, built = _dossier.build_dossiers(
            rows, url_thumb, business, cfg_for_osint, orc.divine, _fetch_bytes, outdir,
            serpapi_key=getattr(cfg_for_osint, "serpapi_key", ""))
        print(f"[LinkThief] dossier: {pics} picture(s), {built} high-rank dossier(s) "
              f"-> {outdir}/dossier_pics, {outdir}/dossiers")
    return csv_path


def _get_api_key(cli_key: str | None) -> str:
    key = cli_key or os.getenv("SERPAPI_KEY") or os.getenv("SERPAPI_API_KEY") or ""
    if not key:
        try:
            key = input("API key: ").strip()
        except EOFError:
            key = ""
    return key


def ignite(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="LinkThief, LinkedIn-to-email enumeration via public search "
                    "(authorized use only).",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--business", help="Business name exactly as it appears on "
                                      "LinkedIn (e.g. \"Full Lab\").")
    p.add_argument("--email-domain", default="",
                   help="Corporate email domain for generated addresses "
                        "(e.g. full-lab.com).")
    p.add_argument("--format", dest="email_format", default=None,
                   help="Email format. Tokens: {first} {last} {f} {l}. "
                        "e.g. {f}{last}=jsmith, {first}.{last}=john.smith. "
                        "Omit to generate the common patterns for every name.")
    p.add_argument("--out", default="./linkthief_out",
                   help="Output directory (default: ./linkthief_out).")
    p.add_argument("--max-results", type=int, default=0,
                   help="Max results to page through; 0 = no cap (default), page until the provider is exhausted.")
    p.add_argument("--sleep", type=float, default=None,
                   help="Fixed seconds between SerpAPI pages. Omit for a jittered "
                        "pace (about 0.737 to 1.373s) that avoids a flat cadence.")
    p.add_argument("--country", default="us",
                   help="Two-letter country to search from (default: us).")
    p.add_argument("--api-key", default=None,
                   help="API key for the chosen --engines provider (default serpapi). "
                        "Each provider also reads its own env var.")
    p.add_argument("--engines", default="",
                   help="Provider preference order (keys from env): serpapi,serper,"
                        "tavily,brave,exa,parallel,firecrawl,tinyfish,duckduckgo,"
                        "searxng.")
    p.add_argument("--discover-company", action="store_true",
                   help="Discover the linkedin.com/company page from --domain "
                        "and exit.")
    p.add_argument("--domain", default="",
                   help="Domain for --discover-company (e.g. full-lab.com).")
    p.add_argument("--yes", action="store_true",
                   help="Assume yes to confirmation prompts (automation).")
    p.add_argument("--dossier", action="store_true",
                   help="Build an SE dossier: a best-effort profile picture for "
                        "everyone found, plus a deep OSINT pass (talks/publications/"
                        "social/GitHub) for high-rank titles (President/VP/C/D-level/"
                        "manager/IT).")
    p.add_argument("--all-engines", action="store_true",
                   help="Fan the query out to EVERY keyed provider and merge the "
                        "results (deduped by profile URL) instead of using just one. "
                        "Uses normalized seam results, so SerpAPI's rich profile "
                        "extensions are not included in this mode.")
    args = p.parse_args(argv)

    order = tuple(e.strip() for e in (args.engines or "").split(",") if e.strip()) or None
    # --api-key is the key for whichever engine --engines selects (first in the
    # list, default serpapi); each provider's own env var still works too.
    _KEYFIELD = {"serpapi": "serpapi_key", "serper": "serper_key",
                 "tavily": "tavily_key", "brave": "brave_key", "exa": "exa_key",
                 "parallel": "parallel_key", "firecrawl": "firecrawl_key",
                 "tinyfish": "tinyfish_key", "searxng": "searxng_url"}
    _chosen = order[0] if order else "serpapi"
    _kw = ({_KEYFIELD[_chosen]: args.api_key}
           if args.api_key and _chosen in _KEYFIELD else {})
    cfg = orc.OracleConfig(order=order, **_kw)
    active = orc.active_oracle(cfg)
    # The rich path (profile extensions) needs the serpapi SDK + a key.
    serpapi_rich = (active == "serpapi" and serpapi is not None
                    and bool(cfg.serpapi_key) and not args.all_engines)

    if args.discover_company:
        if serpapi is None or not cfg.serpapi_key:
            print("ERROR: --discover-company needs SerpAPI (key + the serpapi SDK).",
                  file=sys.stderr)
            return 2
        if not args.domain:
            print("ERROR: --discover-company requires --domain.", file=sys.stderr)
            return 2
        url = unveil_company_url(forge_client(cfg.serpapi_key), args.domain,
                                   args.business or "", assume_yes=args.yes)
        print(url or "(none)")
        return 0 if url else 1

    if not active:
        print("ERROR: no search-provider key found (set one of SERPAPI_KEY, "
              "SERPER_API_KEY, TAVILY_API_KEY, BRAVE_API_KEY, EXA_API_KEY, "
              "PARALLEL_API_KEY, FIRECRAWL_API_KEY, TINYFISH_API_KEY, or "
              "SEARXNG_URL; DuckDuckGo needs no key).", file=sys.stderr)
        return 2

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
            args.email_domain = input("Email domain (e.g. full-lab.com): ").strip()
        except EOFError:
            args.email_domain = ""

    if args.email_format:
        formats = [args.email_format]
    else:
        formats = DEFAULT_FORMATS
        print("[LinkThief] no --format given; generating patterns: "
              + ", ".join(formats))

    if serpapi_rich:
        transmute(forge_client(cfg.serpapi_key), args.business, args.email_domain,
                formats, args.out, max_results=args.max_results, sleep_s=args.sleep,
                country=args.country, dossier=args.dossier, seam_cfg=cfg)
    else:
        if args.all_engines:
            print("[LinkThief] fan-out across all keyed providers: "
                  + ", ".join(cfg.available()))
        else:
            print(f"[LinkThief] SerpAPI not active; using fallback provider: {active}")
        transmute(None, args.business, args.email_domain, formats, args.out,
                max_results=args.max_results, provider_cfg=cfg,
                dossier=args.dossier, seam_cfg=cfg, all_engines=args.all_engines)
    return 0


if __name__ == "__main__":
    raise SystemExit(ignite())
