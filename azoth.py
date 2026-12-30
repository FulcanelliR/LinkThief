#!/usr/bin/env python3
"""Azoth -- recover a hidden surname from a mashed LinkedIn vanity-URL slug.

Azoth is the alchemists' universal solvent; here it dissolves a fused vanity-URL
slug back into its component names. (Formerly name_recover.)

An `obfuscated` profile hides the surname in the display name ("Mark B.") but the
vanity-URL slug often still carries it mashed ("markblanco1"). The first name is
already known from the result title, so recovery is: strip the LinkedIn serial,
anchor on the known first name, and match the leftover against a bundled surname
dictionary, tolerating recognised trailing junk (a US-state / location tag, a
credential, a couple of stray letters). Every plausible split is scored and
returned ranked high->low -- nothing is asserted as certain. Deterministic, no
network.

Dictionaries are our own bundled lists, read from this file's directory:
  names_surnames.txt  / names_first.txt  -- one entry per line "<name>[,<count>]",
most-frequent first. When a list is absent the recoverer is a no-op (the row
stays `obfuscated`), by design -- the slug simply could not be split.

Author: Fulcanelli Rosetta
License: GNU Affero General Public License v3.0 (AGPL-3.0). See LICENSE.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass

# US-state / location tags a slug may append after a surname -- now in the
# co-located name_lexicon.json (one editable lexicon shared with the parser).
def _load_location_tags():
    """Read the location tags from name_lexicon.json beside this module. Missing or
    unreadable file -> empty set: those tails stay unrecognised and the slug stays
    `obfuscated`, matching azoth's no-op-on-missing-data stance."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "name_lexicon.json")
    try:
        with open(p, encoding="utf-8") as fh:
            return frozenset(json.load(fh).get("location_tag", ()))
    except (OSError, ValueError):
        return frozenset()


LOCATION_TAGS = _load_location_tags()

_DATA_FILES = {"surname": "names_surnames.txt", "first": "names_first.txt"}
_CACHE: dict[str, dict[str, int]] = {}


def _norm(s: str) -> str:
    """Lowercase, strip accents, drop everything but [a-z0-9]."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", s.lower())


def imbibe_name_dict(kind: str, path: str = "") -> dict[str, int]:
    """Load a bundled name list into {normalized_name: rank} (rank 0 = most
    frequent). Cached. Missing file -> {} (recovery becomes a no-op)."""
    if kind in _CACHE and not path:
        return _CACHE[kind]
    fname = _DATA_FILES.get(kind, "")
    if not fname and not path:
        return {}
    p = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)
    out: dict[str, int] = {}
    try:
        with open(p, encoding="utf-8") as f:
            rank = 0
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                name = _norm(line.split(",")[0])
                if len(name) >= 2 and name not in out:
                    out[name] = rank
                    rank += 1
    except OSError:
        out = {}
    if not path:
        _CACHE[kind] = out
    return out


@dataclass
class SurnameCandidate:
    first: str          # the first name this split pairs the surname with
    surname: str        # recovered surname (may be two words for a compound)
    tail: str           # leftover after the surname (junk: location/cred/serial)
    score: float        # higher = more confident
    via: str            # "anchored" (slug led with the known first name) |
    #                     "firstname-dict" (slug led with a different legal first)

    @property
    def confidence(self) -> str:
        # label from the shape of the split, not the raw score: only a clean
        # exact-cover anchored match is "high"; a leftover tail or a compound is
        # less certain. (score still drives the ranking order.)
        if " " in self.surname:               # compound of two dictionary surnames
            return "medium"
        if not self.tail:                      # surname covered the whole remainder
            return "high" if self.via == "anchored" else "medium"
        if self.tail.isdigit() or len(self.tail) <= 2:   # serial / location / short
            return "medium" if self.via == "anchored" else "low"
        return "low"


def _is_credential_tail(tail: str, credentials: set, max_parts: int = 4,
                        max_code: int = 14) -> bool:
    """A trailing letter-run with no digits is almost always stacked credentials:
    people append their certs/degrees to the end of a mashed handle
    ('johnsmithphdmba' -> smith + phd + mba). True when the whole tail segments,
    left to right, into a short sequence of known credential codes. A segmentation
    DP (not greedy) so 'phd'+'mba' is found even when a greedy longest-first prefix
    would wander; capped at max_parts so a real surname is not shredded into tiny
    codes, and letters-only so a leftover serial digit never counts."""
    if not tail or not tail.isalpha() or not credentials:
        return False
    n = len(tail)
    dp = [None] * (n + 1)           # dp[i] = fewest cred codes covering tail[:i]
    dp[0] = 0
    for i in range(1, n + 1):
        for j in range(max(0, i - max_code), i):
            if dp[j] is not None and tail[j:i] in credentials:
                cand = dp[j] + 1
                if dp[i] is None or cand < dp[i]:
                    dp[i] = cand
    return dp[n] is not None and dp[n] <= max_parts


def _tail_quality(tail: str, surnames: dict, credentials: set) -> float:
    """How acceptable the leftover after the surname is. <0 means reject."""
    if not tail:
        return 1.0
    if tail in surnames:            # a second surname -> compound name
        return 0.8
    if tail.isdigit() or tail in LOCATION_TAGS or tail in credentials:
        return 0.5
    if _is_credential_tail(tail, credentials):   # trailing stacked certs/degrees
        return 0.5
    if len(tail) <= 2:
        return 0.2
    return -1.0                     # unrecognised long tail -> not a clean split


def _rank_bonus(name: str, table: dict) -> float:
    """More common names score a little higher (0..1), as a tiebreak."""
    rank = table.get(name)
    if rank is None:
        return 0.0
    return max(0.0, 1.0 - rank / 50000.0)


def _match_surnames(rem: str, surnames: dict, credentials: set, first: str,
                    via: str) -> list[SurnameCandidate]:
    base = 3.0 if via == "anchored" else 1.5
    out: list[SurnameCandidate] = []
    for cut in range(len(rem), 1, -1):          # longest prefix first
        sur = rem[:cut]
        if sur not in surnames:
            continue
        tail = rem[cut:]
        tq = _tail_quality(tail, surnames, credentials)
        if tq < 0:
            continue
        score = (base + tq + _rank_bonus(sur, surnames)
                 + min(len(sur), 8) / 16.0)
        out.append(SurnameCandidate(first, sur, tail, round(score, 3), via))
        if tail and tail in surnames and len(tail) >= 3:    # compound surname
            comp = f"{sur} {tail}"
            cscore = base + 1.0 + _rank_bonus(sur, surnames)
            out.append(SurnameCandidate(first, comp, "", round(cscore, 3), via))
    return out


def revive_candidates(first: str, slug: str, *, surnames: dict,
                       firstnames: dict | None = None,
                       credentials: set | None = None,
                       max_candidates: int = 5) -> list[SurnameCandidate]:
    """Ranked surname guesses for a mashed slug, best first. [] if none plausible
    or no dictionary is loaded. `surnames`/`firstnames` are {name: rank} maps."""
    firstnames = firstnames or {}
    credentials = credentials or set()
    if not surnames:
        return []
    first_n = _norm(first)
    # Cut the auto-generated slug suffix from the FIRST digit on. When no custom URL
    # is set LinkedIn appends a random public-ID hash (e.g. '...34sd213g'); a real
    # name never contains a digit, so the first digit marks where the name ends and
    # a mashed hash no longer blocks surname recovery.
    base = re.sub(r"\d.*$", "", _norm(slug))
    if not base:
        return []
    cands: list[SurnameCandidate] = []
    # Path A: the slug leads with the first name we already have from the title.
    if first_n and base.startswith(first_n) and len(base) > len(first_n):
        cands += _match_surnames(base[len(first_n):], surnames, credentials,
                                 first_n, "anchored")
    # Path B: the slug may lead with a different (legal) first name -- a nickname
    # / legal-name mismatch; the slug's first name becomes a tagged alternate.
    if firstnames:
        for n in range(2, min(len(base), 12) + 1):
            fn = base[:n]
            if fn == first_n or fn not in firstnames:
                continue
            # Skip a dictionary first name that is only a prefix of the known first
            # name (title 'Darin' + slug 'dar...' -> bogus 'dar' + surname). A real
            # alternate legal name is never a prefix of the title name, so genuine
            # nickname/legal-name splits still fire.
            if first_n and first_n.startswith(fn):
                continue
            cands += _match_surnames(base[n:], surnames, credentials, fn,
                                     "firstname-dict")
    best: dict[tuple, SurnameCandidate] = {}
    for c in cands:
        key = (c.first, c.surname)
        if key not in best or c.score > best[key].score:
            best[key] = c
    return sorted(best.values(),
                  key=lambda c: (-c.score, c.surname))[:max_candidates]
