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
- **Classified names**, not discarded:
  | Category | Meaning | Example |
  |---|---|---|
  | `clean` | `first last` | `john smith` |
  | `initial_trunc` | single-letter last name | `jane d` |
  | `credential` | trailing credential stripped | `bob jones md` |
  | `rejected` | cannot form a clean name (saved with a reason) | `user-12345` |
- **Serial stripping.** LinkedIn appends disambiguation suffixes to many slugs
  (e.g. `john-smith-4a2b9c`); the trailing serial is removed so the profile parses
  cleanly instead of being rejected.
- **Honorific and credential handling.** Drops a leading honorific (`dr alice brown` to
  `alice brown`) and a trailing credential (`bob jones md`), and keeps multi-word
  surnames (`jose-de-la-cruz` to `jose` / `de la cruz`).
- **Email formats.** Pass one format with `--format`, or omit it to generate the common
  patterns for every name.
- **Spray list.** A plain `..._emails.txt` of every generated address, de-duplicated and
  sorted, is written next to the CSV.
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
--api-key           SerpAPI key (else SERPAPI_KEY env var, else prompt).
--discover-company  Discover the linkedin.com/company page from --domain and exit.
--domain            Domain for --discover-company.
--yes               Assume yes to confirmation prompts (for automation).
```

---

## Output

LinkThief writes two files to the output directory:

**`linkthief_<business>.csv`** with these columns:

| Column | Description |
|---|---|
| `category` | `clean` / `initial_trunc` / `credential` / `rejected` |
| `linkedin_url` | the source LinkedIn profile URL |
| `parsed_first` | parsed first name |
| `parsed_last` | parsed last name |
| `name_source` | where the name came from: `title` or `slug` |
| `headline` | role/company text from the result title (when present) |
| `about` | the result snippet (profile summary) |
| `attempted_emails` | generated address(es), `;`-separated (blank if rejected) |
| `reason` | why an entry was altered or rejected |

Rows are ordered `clean`, `initial_trunc`, `credential`, `rejected`, so the
highest-confidence addresses are at the top and the rejected URLs (for manual review)
at the bottom.

**`linkthief_<business>_emails.txt`**: every generated address, one per line,
de-duplicated and sorted. This is the spray list, and it includes every pattern when
`--format` is omitted.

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
5. Writes everything, including rejected URLs with reasons, to an auditable CSV plus a
   plain spray list.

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
