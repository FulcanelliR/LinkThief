<p align="center">
  <img src="LinkThief.gif" alt="LinkThief" width="400" />
</p>


# LinkThief

**LinkedIn-to-email enumeration via SerpAPI.**

Given a business name, LinkThief searches public LinkedIn profile results, reads the
name, role and summary that LinkedIn exposes in each result, and generates candidate
corporate email addresses. Every result is saved and categorized so nothing is dropped
silently. The messy ones are flagged for review rather than guessed.

> **Discovery only.** LinkThief generates candidate addresses from public LinkedIn
> search results. It does **not** send mail, verify addresses, or test credentials. Use
> it **only** against organizations you are explicitly authorized to assess.

---

## Features

- **Audit-first output.** One CSV row per result URL, so you can review every hit and
  catch false negatives. Nothing is thrown away silently.
- **Name, role and summary from the result.** LinkThief reads the result title
  (`First Last - Role - Company | LinkedIn`) for the name and a role/company headline,
  keeps the result snippet as the profile summary, and falls back to the profile URL
  slug when the title has no usable name. The `name_source` column records which was used.
- **Contact details from the result.** Job title, company, location, experience,
  education, follower and connection counts, pronouns, and any email address printed in
  the result get their own columns when Google shows them. Unclear text is left blank,
  not guessed.
- **Classified names**, not discarded:
  | Category | Meaning | Example |
  |---|---|---|
  | `clean` | `first last` | `john smith` |
  | `initial_trunc` | single-letter last name | `jane d` |
  | `credential` | titles, degrees or certifications removed | `Bob Jones, MD, PhD` |
  | `review` | usable but uncertain (saved with a reason) | `Smith, John` |
  | `rejected` | cannot form a clean name (saved with a reason) | `user-12345` |
- **Serial stripping.** LinkedIn appends disambiguation suffixes to many slugs
  (e.g. `john-smith-4a2b9c`); the trailing serial is removed so the profile parses
  cleanly instead of being rejected.
- **Title handling.** Removes any number of stacked honorifics, suffixes, degrees and
  certifications (`Dr. Bob Jones Jr., OSCP, PNPT` to `bob jones`) and saves them in the
  `titles` column. Anything after a comma is treated as a title, so new certifications
  work without a list update. Surnames that look like titles (`Kim Do`, `Li Ma`) and
  multi-word surnames (`Jose de la Cruz`) are kept.
- **Middle names.** `John Michael Smith` is checked against the profile URL. If the URL
  does not settle it, the row goes to `review` with addresses for both readings.
- **Email formats.** Pass one format with `--format`, or omit it to generate the common
  patterns for every name.
- **List.** A plain `..._emails.txt` of every generated address, de-duplicated, is
  written next to the CSV. Addresses from `review` rows are at the bottom.
- **Company-page discovery.** Optionally find a company's `linkedin.com/company/<slug>`
  page from its domain, filtering out `/in/` profiles and `/jobs/` posts.
- **Throttle-aware.** SerpAPI page requests back off and retry on 503 / rate-limit
  responses instead of dying.

---

## Installation

```bash
git clone https://github.com/FulcanelliR/LinkThief.git
cd LinkThief
pip install -r requirements.txt
```

LinkThief needs a [SerpAPI](https://serpapi.com) key. Set it as an environment variable:

```bash
export SERPAPI_KEY="your_key_here"
```

(You can also pass `--api-key` on the command line, or let it prompt you.)

---

## Usage

**Enumerate emails with a known format:**

```bash
python3 LinkThief.py --business "Acme Corp" --email-domain acme.com --format "{f}{last}" --out ./results
```

**Do not know the format? Omit `--format` to generate the common patterns per name:**

```bash
python3 LinkThief.py --business "Acme Corp" --email-domain acme.com --out ./results
```

**Discover a company's LinkedIn page from its domain:**

```bash
python3 LinkThief.py --discover-company --domain acme.com
```

**All options:**

```
--business          Business name exactly as it appears on LinkedIn.
--email-domain      Corporate email domain for generated addresses (e.g. acme.com).
--format            Email format. Tokens: {first} {last} {f} {l}
                      {f}{last}      -> jsmith
                      {first}.{last} -> john.smith
                      {first}        -> john
                    Omit to generate the common patterns for every name.
--out               Output directory (default: ./linkthief_out).
--max-results       Max SerpAPI results to page through (default: 300).
--sleep             Seconds between SerpAPI pages (default: 1.0).
--country           Two-letter country to search from (default: us).
--api-key           SerpAPI key (else SERPAPI_KEY env var, else prompt).
--discover-company  Discover the linkedin.com/company page from --domain and exit.
--domain            Domain for --discover-company.
--yes               Assume yes to confirmation prompts (for automation).
```

---

## Output

LinkThief writes three files to the output directory:

**`linkthief_<business>.csv`** with these columns:

| Column | Description |
|---|---|
| `category` | `clean` / `initial_trunc` / `credential` / `review` / `rejected` |
| `linkedin_url` | the source LinkedIn profile URL |
| `parsed_first` | parsed first name |
| `parsed_last` | parsed last name |
| `titles` | honorifics, suffixes, degrees and certifications removed from the name |
| `other_name` | nickname or former name shown in brackets or quotes |
| `pronouns` | pronouns shown with the name |
| `name_source` | where the name came from: `title` or `slug` |
| `job_title` | role |
| `company` | company shown for the profile |
| `location` | location |
| `experience` | the result's `Experience:` text |
| `education` | the result's `Education:` text |
| `followers` | follower count |
| `connections` | connection count |
| `public_email` | email address printed in the result (not generated) |
| `headline` | role/company text from the result title (when present) |
| `about` | the result snippet (profile summary) |
| `attempted_emails` | generated address(es), `;`-separated (blank if rejected) |
| `reason` | why an entry was altered or rejected |

Rows are ordered `clean`, `initial_trunc`, `credential`, `review`, `rejected`, so the
highest-confidence addresses are at the top and the flagged entries are listed below
them. Check `company` before using an address: a result can mention the business
without the person working there now.

**`linkthief_<business>_emails.txt`**: every generated address, one per line,
de-duplicated, with `review` addresses after the main list. It includes every pattern
when `--format` is omitted.

**`linkthief_<business>_raw.json`**: the unmodified SerpAPI result for each profile.

---

## Email format tokens

| Token | Meaning | Example (`John Smith`) |
|---|---|---|
| `{first}` | full first name | `john` |
| `{last}` | full last name | `smith` |
| `{f}` | first initial | `j` |
| `{l}` | last initial | `s` |

Examples: `{f}{last}` to `jsmith`, `{first}.{last}` to `john.smith`, `{first}{l}` to `johns`.

When `--format` is omitted, LinkThief generates: `{first}.{last}`, `{f}{last}`,
`{first}{last}`, `{first}`, `{f}.{last}`, `{first}{l}`.

---

## How it works

1. Queries SerpAPI with `site:linkedin.com/in "<business>"` and pages through results,
   backing off on rate limits.
2. For each `linkedin.com/in/` result, reads the name and role/company from the result
   title, and keeps the snippet as the profile summary.
3. Classifies and parses the name into first/last (stripping LinkedIn serials,
   honorifics, and credentials); falls back to the URL slug when the title has no usable
   name.
4. Renders candidate email(s) from the parsed name, using your format or the common
   patterns.
5. Writes everything, including rejected URLs with reasons, to an auditable CSV, a plain
   list, and the raw results.

---

## Tests

```bash
python3 -m unittest
```

The tests run offline and need no API key.

---

## Legal and ethical use

LinkThief is intended for **authorized security assessments** (penetration tests,
red-team engagements, and your own organization's security review). It only reads
publicly available search results and does not interact with target systems or people.

You are responsible for ensuring you have permission to assess any organization you
point it at. Do not use LinkThief for harassment, unsolicited contact, or any unlawful
purpose.

---

## License

Released under the GNU Affero General Public License v3.0 (AGPL-3.0). See [LICENSE](LICENSE).

Portions adapted from [SirPapiSearch](https://github.com/clayhax/SirPapiSearch) by clayhax,
used under the MIT License. See [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES).
