# LinkThief

**LinkedIn-to-email enumeration via SerpAPI.**

Given a business name, LinkThief searches public LinkedIn profile results, parses each
profile into a first/last name, and generates candidate corporate email addresses using
a configurable format. Every result is saved and categorized so nothing is silently
dropped — including the messy ones, which are flagged for review rather than guessed.

> **Discovery only.** LinkThief generates candidate addresses from public LinkedIn
> result URLs. It does **not** send mail, verify addresses, or test credentials. Use it
> **only** against organizations you are explicitly authorized to assess.

---

## Features

- **Audit-first output** — one CSV row per result URL, so you can review every hit and
  catch false negatives. Nothing is thrown away silently.
- **Smart slug parsing** — LinkedIn profile slugs are classified, not discarded:
  | Category | Meaning | Example slug |
  |---|---|---|
  | `clean` | `first-last` | `john-smith` |
  | `initial_trunc` | single-letter last name | `jane-d` |
  | `credential` | trailing credential stripped | `bob-jones-md` |
  | `rejected` | can't form a clean name (saved with a reason) | `user-12345` |
- **Serial stripping** — LinkedIn appends disambiguation suffixes to many slugs
  (e.g. `john-smith-4a2b9c`); the trailing serial is removed so the profile parses
  cleanly instead of being rejected.
- **Honorific / particle handling** — drops leading honorifics (`dr-alice-brown` →
  `alice brown`) and keeps name particles (`jose-de-la-cruz` → `jose de la cruz`).
- **Configurable email format** — `{first}`, `{last}`, `{f}`, `{l}` tokens.
- **Company-page discovery** — optionally find a company's
  `linkedin.com/company/<slug>` page from its domain, filtering out `/in/` profiles
  and `/jobs/` posts.

---

## Installation

```bash
git clone https://github.com/<your-username>/LinkThief.git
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

**Enumerate emails for a business:**

```bash
python3 LinkThief.py --business "Acme Corp" --email-domain acme.com --format "{f}{last}" --out ./results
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
                    (default: {first}.{last})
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

LinkThief writes a single CSV (`linkthief_<business>.csv`) with these columns:

| Column | Description |
|---|---|
| `category` | `clean` / `initial_trunc` / `credential` / `rejected` |
| `linkedin_url` | the source LinkedIn profile URL |
| `parsed_first` | parsed first name |
| `parsed_last` | parsed last name |
| `attempted_email` | generated email (blank if rejected) |
| `reason` | why an entry was altered or rejected |

Rows are ordered `clean` → `initial_trunc` → `credential` → `rejected`, so the highest-
confidence addresses are at the top and the rejected URLs (for manual review) at the
bottom.

---

## Email format tokens

| Token | Meaning | Example (`John Smith`) |
|---|---|---|
| `{first}` | full first name | `john` |
| `{last}` | full last name | `smith` |
| `{f}` | first initial | `j` |
| `{l}` | last initial | `s` |

Examples: `{f}{last}` → `jsmith` · `{first}.{last}` → `john.smith` · `{first}{l}` → `johns`

---

## How it works

1. Queries SerpAPI with `site:linkedin.com/in "<business>"` and pages through results.
2. Extracts the `<slug>` from each `linkedin.com/in/<slug>` URL.
3. Classifies and parses the slug into a first/last name (stripping LinkedIn serials,
   honorifics, and credentials along the way).
4. Renders a candidate email from the parsed name using your chosen format.
5. Writes everything — including rejected URLs with reasons — to an auditable CSV.

---

## Legal & ethical use

LinkThief is intended for **authorized security assessments** (penetration tests, red-team
engagements, and your own organization's security review). It only reads publicly available
search results and does not interact with target systems or people.

You are responsible for ensuring you have permission to assess any organization you point it
at. Do not use LinkThief for harassment, unsolicited contact, or any unlawful purpose.

---

## License

Released under the MIT License. See [LICENSE](LICENSE).
