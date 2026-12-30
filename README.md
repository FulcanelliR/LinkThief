# LinkThief

<p align="center">
  <img src="LinkThief.gif" alt="Thief" width="400" />
</p>

`nemini confidite`

**LinkedIn to corporate email. Authorized recon only.**

Give it a company name. It reads the public LinkedIn profiles that come back in
search, pulls the name, role and summary out of each result, and builds the
corporate email addresses those people most likely use. Every hit is saved and
sorted. Names it isn't sure about get flagged, not guessed. Point it at a target
you are cleared to assess.

## Providers

LinkThief runs one query, `site:linkedin.com/in "<business>"`, and keeps only the
`linkedin.com/in/` URLs that come back. So a provider earns its keep here only if it
honors a `site:` filter and returns LinkedIn profiles. The query fans out through a
shared seam (`oracle.py`): set one key and that is the engine, set several and they
run in preference order with fallback, so one dead provider does not kill the run.
DuckDuckGo needs no key. By default one provider answers; pass `--all-engines` to
fire every keyed provider at once and merge the results, deduped by profile URL.

**Harvest engines (what you actually want):**

| Provider | Env var | Notes |
|---|---|---|
| SerpAPI | `SERPAPI_KEY` | Google dork, the workhorse; also the rich-extraction path |
| Serper | `SERPER_API_KEY` | Google dork, paginates on the free tier |
| Firecrawl | `FIRECRAWL_API_KEY` | honors `site:`, scales in one call |
| TinyFish | `TINYFISH_API_KEY` | keyword, good hit rate |
| Brave | `BRAVE_API_KEY` | keyword, paced at ~1 q/s |
| Tavily | `TAVILY_API_KEY` | semantic with a soft domain filter; works, less precise |
| DuckDuckGo | *(none, keyless)* | keyword fallback, no key needed |

**Also wired through the shared seam, but weak or useless for LinkThief:**

- **Parallel** (`PARALLEL_API_KEY`): no domain filter and no operator syntax, so the
  `site:` dork gets stripped to plain terms. You get general web results and the
  `/in/` filter throws out nearly all of them, so effectively zero profiles. It only
  rides along because the seam is shared with the other tools.
- **Exa** (`EXA_API_KEY`): semantic/neural, not a dork engine. Returns a trickle of
  `/in/` hits and bills per search. Supplementary at best.
- **SearXNG** (`SEARXNG_URL`): self-hosted meta-search. Untested here; what it returns
  depends entirely on the instance you point it at.

Heads-up: the seam's default order includes Exa and Parallel, so if one of those is
the only key you have set, a run comes back nearly empty. Pass `--engines` to force a
real harvest engine (for example `--engines serper`).

## What you get

Three files per run:

- A CSV, one row per URL, so you can audit every hit. Name, role, company,
  location, pronouns, and any address LinkedIn printed each get a column. Blank
  where the result was thin, never filled in with a guess. A `name_source` column
  says whether the name came from the result title or the URL slug.
- A `..._emails.txt`, every generated address, deduped. Addresses off `review`
  rows sit at the bottom so they do not poison the top of the list.
- A `..._raw.json`, the untouched provider output. Every row traces back to it.

## Name categories

| Category | Meaning |
|---|---|
| `clean` | `first last` |
| `obfuscated` | surname hidden (`Mark B.`), recovered candidates listed |
| `credential` | titles, degrees or certifications stripped off the name |
| `review` | usable, but the name was uncertain (saved with a reason) |
| `rejected` | no clean name could be formed (saved with a reason) |

**Surname recovery (azoth).** When the display name hides the surname but the
vanity-URL slug still carries it mashed together (`markblanco1`), azoth anchors on
the known first name, strips the LinkedIn serial, and matches the rest against
bundled name dictionaries. Every split is scored, ranked high to low, and printed
`UNVERIFIED`. Nothing is auto-sent.

**Title handling.** Stacked front titles, degrees and certifications
(`Dr. Bob Jones Jr., OSCP, PNPT` becomes `bob jones`) come off and get saved in a
column. Surname particles (`de la`, `van der`, `von`), conjunction-joined surnames
(`Garcia y Lopez`) and multi-word names are left intact.

## Dossier (`--dossier`)

Off by default. It spends extra searches, so you opt in.

Everyone it finds gets a best-effort profile picture, saved as
`dossier_pics/<Name>.<ext>`. Best-effort is the honest word for it. A LinkedIn
headshot sits behind auth, so the picture only lands when the search provider
hands back a public thumbnail. Do not expect a face for everyone.

High-rank people only (President/Founder, VP, C-level, Director, Manager, IT,
matched on the parsed title) get an identity-correlation pass written to
`dossiers/<Name>.md`:

- **Reverse-image** the headshot through SerpAPI Google Lens: the other pages
  carrying the same or a close photo. This one needs a SerpAPI key. No other
  provider does reverse-image.
- **Semantic search** (best on Exa) for the person's likely handles and profiles.
- Those get **correlated** onto known profile hosts and scored `LIKELY` or `WEAK`
  by whether the name and company line up.
- If `imagehash` is installed, each candidate's `og:image` is perceptually matched
  against the seed photo, and a match is marked `CONFIRMED-PHOTO`. Without
  `imagehash` it falls back to name-scoring and still runs.

The rank gate is deliberate. Rank-and-file get a picture and nothing else, so a
run does not blow up into thousands of searches.

Everything in a dossier is public-source and marked `UNVERIFIED`. Nothing is
contacted. Matching the same face across different photos is not built: that needs
a face-recognition model, it is miserable on Windows, and it is wrong often enough
that it has no business auto-asserting who someone is.

## Install

```bash
pip install -r requirements.txt   # requests, beautifulsoup4, serpapi; imagehash optional (dossier photo match)
```

## Usage

```bash
export SERPAPI_KEY="your_key"        # or SERPER_API_KEY / TAVILY_API_KEY / BRAVE_API_KEY / ...

# common patterns for every name:
python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com

# one fixed format:
python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com --format "{f}{last}"

# pick the provider order:
python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com --engines serper,brave

# fire every provider you have a key for and merge, deduped:
python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com --all-engines

# build dossiers on the way through:
python3 LinkThief.py --business "Full Lab" --email-domain full-lab.com --dossier

# find the company page from a domain:
python3 LinkThief.py --discover-company --domain full-lab.com
```

Flags: `--business`, `--email-domain`, `--format` (omit for the common patterns),
`--out` (default `./linkthief_out`), `--max-results` (**default 0 = no cap**: pages
until the provider runs dry, set a number to bound it), `--engines`, `--all-engines` (fan out to every keyed
provider, deduped), `--api-key` (else env), `--country`, `--sleep`, `--dossier`,
`--discover-company`, `--domain`, `--yes` (unattended).

Email-format tokens: `{first}` `{last}` `{f}` `{l}`. So `{f}{last}` gives `jsmith`,
`{first}.{last}` gives `john.smith`.

## Known limits

Straight talk, no surprises:

- It generates addresses. It does not send, verify, or test them. That is your
  call and your infrastructure.
- Recovered surnames are guesses. azoth ranks them and marks them `UNVERIFIED`.
  Confirm by eye. They are never auto-sent.
- The first-name dictionary is US-centric (SSA / US Census), so non-US given names
  recover worse.
- Identity comes from the public result. A thin or wrapped result leaves fields
  blank instead of guessing, and can push the row to `review`.
- URL recovery is offline by default. `recover_profile_url` touches the network
  only when you ask it to (`resolve=True`).
- Dossier pictures are spotty by nature. See the dossier section.
- `--max-results 0` means real spend. It will page a paid provider to the end.
  Set a number if you want a ceiling on credits.

## Tests

```bash
python3 -m unittest
```

Keys come from the environment. None are stored in code or in this repo.

**Author:** Fulcanelli Rosetta
**License:** GNU Affero General Public License v3.0 (AGPL-3.0). See `LICENSE`.
**Third-party data:** the bundled name lists are public-domain U.S. Census / SSA
data. See `THIRD_PARTY_NOTICES.md`.
