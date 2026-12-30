#!/usr/bin/env python3
# nemini confidite
"""dossier: a social-engineering dossier pass for LinkThief.

Everyone LinkThief finds gets a best-effort profile picture saved under their
name. HIGH-RANK people (President/Founder, VP, C-level, Director/D-level, Manager,
IT) additionally get an identity-correlation pass:
  - deep OSINT through the shared seam (talks, publications, contracts, social,
    a GitHub association);
  - reverse-image search on the seed photo via SerpAPI Google Lens - the other
    pages carrying the same or a very similar headshot (SerpAPI-only; no other
    provider does reverse-image);
  - semantic profile discovery through the seam (best on Exa if keyed) to turn
    up the person's likely handles/profiles across the web;
  - correlation of those into confidence-scored candidate profiles, optionally
    upgraded to CONFIRMED-PHOTO when a candidate's og:image perceptually matches
    the seed photo (needs the optional `imagehash` + Pillow; degrades to
    name-scoring without them).
The rank gate keeps a run from exploding - only the people worth the extra
searches get them. Matching the same FACE across DIFFERENT photos is out of
scope here (needs a face-recognition model); this does same-image matching only.

Everything here is DISCOVERY of PUBLIC results, saved for the operator to
confirm; every finding is marked UNVERIFIED. The picture is best-effort: a
LinkedIn headshot is auth-walled, so it is only saved when the search provider
exposes a public thumbnail (spotty by nature). Network is INJECTED (a `divine`
search callable and a `fetch` byte-getter) so the logic is unit-testable offline.

Author: Fulcanelli Rosetta
License: GNU Affero General Public License v3.0 (AGPL-3.0). See LICENSE.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

# Rank gate: title -> seniority label (first match wins). Order matters so the
# most senior wins when a title stacks (e.g. "VP of IT" -> VP).
_SENIOR_PATTERNS = [
    (r"\bc[-\s]?level\b|\bcxo\b|\bchief\b|\bc[tefiosmr]o\b", "C-level"),
    (r"\b(president|founder|co-?founder|owner|principal|managing partner|partner)\b",
     "President/Founder"),
    (r"\b(vice[-\s]?president|vp|svp|evp|avp)\b", "VP"),
    (r"\b(director|head of|d[-\s]?level)\b", "Director"),
    (r"\b(manager|mgr|supervisor|team lead|lead)\b", "Manager"),
    (r"\b(information technology|\bit\b|sys ?admin|systems? admin(?:istrator)?|devops|"
     r"infrastructure|network (?:engineer|admin|administrator)|ciso|infosec|"
     r"security|cyber|helpdesk|help desk)\b", "IT"),
]


def classify_seniority(job_title: str, headline: str = "") -> str:
    """Return a seniority label for a high-rank title, or '' for everyone else."""
    text = ("%s %s" % (job_title or "", headline or "")).lower()
    for pattern, label in _SENIOR_PATTERNS:
        if re.search(pattern, text):
            return label
    return ""


def osint_queries(name: str, company: str = "") -> dict:
    """The deep-OSINT dork set for one high-rank person."""
    name = (name or "").strip()
    company = (company or "").strip()
    base = '"%s"%s' % (name, ' "%s"' % company if company else "")
    return {
        "talks": '%s (conference OR keynote OR speaker OR webinar OR panel OR presentation)' % base,
        "publications": '%s (whitepaper OR author OR published OR research OR paper)' % base,
        "news_contracts": '%s (contract OR award OR partnership OR acquisition OR "press release")' % base,
        "social": '%s (site:twitter.com OR site:x.com OR site:facebook.com OR '
                  'site:instagram.com OR site:github.com OR site:medium.com)' % base,
        "github": '"%s" site:github.com%s' % (name, (" " + company) if company else ""),
    }


def gather_osint(name: str, company: str, divine, cfg, per_query: int = 5) -> dict:
    """Run each deep-OSINT query through the injected seam `divine(q, cfg, max_results)`.
    Returns {category: [{title, link, snippet}]}; never raises for one failed query."""
    out: dict = {}
    for cat, q in osint_queries(name, company).items():
        try:
            results = divine(q, cfg, max_results=per_query) or []
        except Exception:  # noqa: BLE001 - one dead query must not sink the dossier
            results = []
        rows = []
        for r in results[:per_query]:
            link = (r.get("link") or "").strip()
            if link:
                rows.append({"title": (r.get("title") or "").strip(),
                             "link": link,
                             "snippet": (r.get("snippet") or "").strip()[:200]})
        out[cat] = rows
    return out


_GH_SKIP = {"about", "features", "pricing", "orgs", "topics", "search", "sponsors",
            "login", "join", "marketplace", "settings", "explore", "enterprise"}


def extract_github(osint: dict, name: str = "") -> list:
    """Pull plausible github.com/<user> profile handles out of the gathered OSINT."""
    found = set()
    for cat in ("github", "social"):
        for hit in osint.get(cat, []):
            m = re.search(r"github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))", hit.get("link", ""))
            if m and m.group(1).lower() not in _GH_SKIP:
                found.add("github.com/" + m.group(1))
    return sorted(found)


def save_picture(thumb_url: str, name: str, outdir, fetch) -> "str | None":
    """Download a public profile thumbnail to <outdir>/<safe-name>.<ext>, the person's
    name imposed on the filename. `fetch(url) -> bytes | None`. Best-effort: returns the
    path, or None when there is no public thumbnail (the common case for LinkedIn)."""
    if not thumb_url:
        return None
    data = fetch(thumb_url)
    if not data:
        return None
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip()).strip("_") or "unknown"
    stem = thumb_url.lower().split("?")[0]
    ext = next((e for e in (".png", ".gif", ".webp", ".jpeg") if stem.endswith(e)), ".jpg")
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / (safe + ext)
    n = 1
    while path.exists():
        path = outdir / ("%s_%d%s" % (safe, n, ext))
        n += 1
    path.write_bytes(data)
    return str(path)


_PROFILE_HOSTS = ("twitter.com", "x.com", "github.com", "linkedin.com",
                  "facebook.com", "instagram.com", "medium.com", "about.me",
                  "mastodon", "keybase.io", "youtube.com", "bsky.app")


def reverse_image(photo_url: str, serpapi_key: str, limit: int = 20) -> list:
    """SerpAPI Google Lens reverse-image: other pages carrying this exact/similar
    photo. Returns [{title, link, source}]. [] when no key/photo, the `serpapi`
    client is missing, or the call fails. SerpAPI-only - no other seam provider
    does reverse-image (engine=google_lens, verified against serpapi.com docs)."""
    if not (photo_url and serpapi_key):
        return []
    try:
        import serpapi
    except Exception:  # noqa: BLE001 - optional dep
        return []
    try:
        client = serpapi.Client(api_key=serpapi_key)
        data = dict(client.search({"engine": "google_lens", "url": photo_url}))
    except Exception:  # noqa: BLE001 - network/plan/parse; one dead call is not fatal
        return []
    out = []
    for m in (data.get("visual_matches") or [])[:limit]:
        link = (m.get("link") or "").strip()
        if link:
            out.append({"title": (m.get("title") or "").strip(), "link": link,
                        "source": (m.get("source") or "").strip()})
    return out


def semantic_profiles(name: str, company: str, divine, cfg, limit: int = 8) -> list:
    """Semantic candidate discovery through the seam (best on Exa if keyed): the
    person's likely profiles/handles. Returns [{title, link, snippet}]."""
    name = (name or "").strip()
    if not name:
        return []
    base = '"%s"%s' % (name, ' "%s"' % company.strip() if company else "")
    q = ('%s profile OR bio OR "about" (twitter OR x.com OR github OR linkedin OR '
         'medium OR mastodon OR "personal site")' % base)
    try:
        results = divine(q, cfg, max_results=limit) or []
    except Exception:  # noqa: BLE001 - one dead query is not fatal
        results = []
    out = []
    for r in results[:limit]:
        link = (r.get("link") or "").strip()
        if link:
            out.append({"title": (r.get("title") or "").strip(), "link": link,
                        "snippet": (r.get("snippet") or "").strip()[:200]})
    return out


def correlate_profiles(name: str, company: str, semantic: list, social: list) -> list:
    """Merge semantic + social hits into unique candidate profiles on known
    profile hosts, each scored LIKELY/WEAK by whether the person's name tokens or
    company appear. Pure. Sorted best-first."""
    toks = [t for t in re.split(r"\s+", (name or "").lower()) if len(t) > 1]
    comp = (company or "").lower().strip()
    seen: dict = {}
    for hit in list(semantic) + list(social):
        link = (hit.get("link") or "").strip()
        if not link:
            continue
        host = re.sub(r"^https?://(www\.)?", "", link).split("/")[0].lower()
        if not any(h in host for h in _PROFILE_HOSTS):
            continue
        key = link.split("?")[0].rstrip("/")
        blob = ((hit.get("title") or "") + " " + (hit.get("snippet") or "")).lower()
        hay = blob + " " + link.lower()
        name_hits = sum(1 for t in toks if t in hay)
        conf = "LIKELY" if (toks and name_hits >= len(toks)) else "WEAK"
        if comp and comp in blob:
            conf = "LIKELY"
        prev = seen.get(key)
        if not prev or (conf == "LIKELY" and prev["confidence"] == "WEAK"):
            seen[key] = {"link": key, "host": host, "confidence": conf,
                         "title": (hit.get("title") or "").strip()}
    rank = {"CONFIRMED-PHOTO": 0, "LIKELY": 1, "WEAK": 2}
    return sorted(seen.values(),
                  key=lambda d: (rank.get(d["confidence"], 3), d["host"], d["link"]))


def _og_image(html) -> str:
    """Best-effort og:image URL from a fetched HTML page (bytes or str)."""
    if not html:
        return ""
    try:
        text = html.decode("utf-8", "ignore") if isinstance(html, (bytes, bytearray)) else str(html)
    except Exception:  # noqa: BLE001
        return ""
    for pat in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']'):
        m = re.search(pat, text, re.I)
        if m:
            return m.group(1).strip()
    return ""


def _img_hash(data):
    """Perceptual dHash of image bytes, or None if imagehash/Pillow absent or the
    bytes are not an image. dHash avoids SciPy (pHash needs it)."""
    if not data:
        return None
    try:
        import imagehash
        from PIL import Image
        return imagehash.dhash(Image.open(io.BytesIO(data)))
    except Exception:  # noqa: BLE001 - optional dep or bad image
        return None


def photo_same(a_bytes, b_bytes, threshold: int = 10):
    """True if two images are the same/near-duplicate (dHash Hamming <= threshold),
    False if clearly different, None if either can't be hashed (dep missing/bad bytes)."""
    ha, hb = _img_hash(a_bytes), _img_hash(b_bytes)
    if ha is None or hb is None:
        return None
    return int(ha - hb) <= threshold


def confirm_by_photo(profiles: list, seed_bytes, fetch, limit: int = 6) -> list:
    """Best-effort: fetch each candidate profile's og:image and perceptually match
    it to the seed photo; upgrade matches to CONFIRMED-PHOTO. No-op (returns
    profiles unchanged) without seed bytes, a fetch callable, or imagehash.
    Mutates and returns `profiles`."""
    if not (seed_bytes and fetch) or _img_hash(seed_bytes) is None:
        return profiles
    for prof in profiles[:limit]:
        try:
            page = fetch(prof["link"])
            img_url = _og_image(page) if page else ""
            if img_url and photo_same(seed_bytes, fetch(img_url)):
                prof["confidence"] = "CONFIRMED-PHOTO"
        except Exception:  # noqa: BLE001 - one dead profile is not fatal
            continue
    profiles.sort(key=lambda d: ({"CONFIRMED-PHOTO": 0, "LIKELY": 1, "WEAK": 2}
                                 .get(d["confidence"], 3), d["host"], d["link"]))
    return profiles


def render_dossier(person: dict, seniority: str, osint: dict, github: list,
                   picture: "str | None", photo_pages: "list | None" = None,
                   profiles: "list | None" = None) -> str:
    """Markdown dossier for one high-rank person (pure)."""
    lines = ["# %s  [%s]" % (person.get("name", "(unknown)"), seniority), ""]
    if person.get("job_title"):
        lines.append("- Title: %s" % person["job_title"])
    if person.get("company"):
        lines.append("- Company: %s" % person["company"])
    if person.get("linkedin_url"):
        lines.append("- LinkedIn: %s" % person["linkedin_url"])
    lines.append("- Picture: %s" % (picture or "(no public thumbnail)"))
    if github:
        lines.append("- GitHub (UNVERIFIED): %s" % ", ".join(github))
    for prof in (profiles or []):
        if prof.get("confidence") == "CONFIRMED-PHOTO":
            lines.append("- Photo-confirmed profile: %s" % prof["link"])
    _TITLES = {"talks": "Talks / speaking", "publications": "Publications / research",
               "news_contracts": "News / contracts", "social": "Open social profiles"}
    for cat in ("talks", "publications", "news_contracts", "social"):
        hits = osint.get(cat, [])
        if hits:
            lines.append("\n## %s  (UNVERIFIED - confirm by eye)" % _TITLES[cat])
            for h in hits:
                lines.append("- %s\n  %s" % (h.get("title") or "(no title)", h["link"]))
    if photo_pages:
        lines.append("\n## Reverse-image hits  (same or similar photo online - UNVERIFIED)")
        for h in photo_pages:
            src = (" [%s]" % h["source"]) if h.get("source") else ""
            lines.append("- %s%s\n  %s" % (h.get("title") or "(no title)", src, h["link"]))
    if profiles:
        lines.append("\n## Correlated profiles  (confidence; UNVERIFIED)")
        for prof in profiles:
            lines.append("- [%s] %s  %s" % (prof["confidence"], prof["host"], prof["link"]))
    lines.append("\n> Open-source discovery of PUBLIC results only. Nothing is confirmed "
                 "or contacted; verify before use.")
    return "\n".join(lines) + "\n"


def build_dossiers(rows, url_thumb: dict, business: str, cfg, divine, fetch,
                   outdir, serpapi_key: str = "") -> tuple:
    """Picture for everyone (best-effort), identity-correlation dossier for
    high-rank only. Returns (pictures_saved, dossiers_written). `rows` are
    EmailRow-likes with parsed_first/parsed_last/job_title/company/headline/
    linkedin_url. `serpapi_key` enables Lens reverse-image (optional)."""
    outdir = Path(outdir)
    pics_dir = outdir / "dossier_pics"
    dos_dir = outdir / "dossiers"
    pics = dossiers = 0
    seen_names: set = set()
    for row in rows:
        name = ("%s %s" % (getattr(row, "parsed_first", ""),
                           getattr(row, "parsed_last", ""))).strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        company = getattr(row, "company", "") or business
        thumb_url = url_thumb.get(getattr(row, "linkedin_url", ""), "")
        if save_picture(thumb_url, name, pics_dir, fetch):
            pics += 1
        seniority = classify_seniority(getattr(row, "job_title", ""),
                                       getattr(row, "headline", ""))
        if not seniority:
            continue
        osint = gather_osint(name, company, divine, cfg)
        github = extract_github(osint, name)
        photo_pages = reverse_image(thumb_url, serpapi_key)
        semantic = semantic_profiles(name, company, divine, cfg)
        profiles = correlate_profiles(name, company, semantic, osint.get("social", []))
        seed_bytes = fetch(thumb_url) if thumb_url else None
        confirm_by_photo(profiles, seed_bytes, fetch)
        person = {"name": name, "job_title": getattr(row, "job_title", ""),
                  "company": company, "linkedin_url": getattr(row, "linkedin_url", "")}
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "unknown"
        dos_dir.mkdir(parents=True, exist_ok=True)
        (dos_dir / (safe + ".md")).write_text(
            render_dossier(person, seniority, osint, github, None,
                           photo_pages, profiles), encoding="utf-8")
        dossiers += 1
    return pics, dossiers
