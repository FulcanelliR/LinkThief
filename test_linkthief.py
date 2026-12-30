"""Offline tests. All people are made up. Run: python -m unittest"""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from LinkThief import (Hit, coagula_rows, assay_name, assay_slug,
                       distill_ore, solve_title, transmute,
                       revive_profile_url, fix_email_list)


class NameTests(unittest.TestCase):
    def check(self, raw, category, first, last):
        n = assay_name(raw)
        self.assertEqual((n.category, n.first, n.last), (category, first, last),
                         f"{raw!r}: {n.reason}")
        return n

    def test_stacked_titles_are_removed(self):
        for raw in ("John Smith, MD, PhD", "John Smith MD PhD", "John Smith Jr.",
                    "John Smith, Ph.D.", "John Smith Ph. D.", "John Smith, PNPT",
                    "John Smith III, Esq.", "Dr. Prof. John Smith",
                    "JOHN SMITH, SHRM-CP", "John Smith (CISSP)",
                    "John Smith, CCNA (R&S)", "John Smith, CompTIA Security+",
                    "John Smith, Some New Cert", "John Smith DO"):
            with self.subTest(raw):
                self.check(raw, "credential", "john", "smith")

    def test_titles_are_kept_for_the_report(self):
        n = assay_name("Dr. John Smith Jr., OSCP, PNPT")
        self.assertEqual(n.titles, ["Dr.", "Jr.", "OSCP", "PNPT"])

    def test_real_names_that_look_like_titles(self):
        self.check("Kim Do", "clean", "kim", "do")
        self.check("Ma Li", "clean", "ma", "li")
        self.check("Yo-Yo Ma", "clean", "yo-yo", "ma")
        self.check("Hon Giac", "clean", "hon", "giac")
        self.check("Jane V", "obfuscated", "jane", "v")
        self.check("Anh Vo Pa", "review", "anh", "pa")

    def test_ordinary_names(self):
        self.check("John Q. Smith", "clean", "john", "smith")
        self.check("Maria de la Cruz", "clean", "maria", "de la cruz")
        self.check("Se\u00e1n O\u2019Brien", "clean", "sean", "obrien")
        self.check("S\u00f8ren \u0141ukasz", "clean", "soren", "lukasz")

    def test_multicultural_particles(self):
        # particles bind to the surname across regions; a distinctive one (van)
        # sweeps in any case, ambiguous short ones (de/da/di) when lowercase as the
        # real convention spells them.
        self.check("Jan van der Berg", "clean", "jan", "van der berg")
        self.check("Leonardo da Vinci", "clean", "leonardo", "da vinci")
        self.check("Giuseppe di Stefano", "clean", "giuseppe", "di stefano")
        self.check("Oscar de la Renta", "clean", "oscar", "de la renta")
        self.check("Maria Van Der Berg", "clean", "maria", "van der berg")

    def test_title_cased_ambiguous_particle_rides_the_alternate(self):
        # a title-cased ambiguous particle ("Da") is not forced into the primary
        # surname (which would mangle a real middle/given token), but the particle-
        # inclusive form is kept as the alternate so both reach email generation.
        n = self.check("Carlos Da Silva", "clean", "carlos", "silva")
        self.assertEqual(n.alt_last, "da silva")

    def test_apostrophe_prefix_folds_and_whole_name_is_safe(self):
        # a standalone apostrophe prefix ('t, d') would be shrunk to a bare letter
        # by _key and dropped; it must be rescued and folded into the surname.
        self.check("Jan 't Hart", "clean", "jan", "t hart")
        # a self-contained apostrophe surname is one token, left intact.
        self.check("Se\u00e1n O\u2019Brien", "clean", "sean", "obrien")
        # a short real surname that is also a particle word is NOT flagged.
        self.check("John Le", "clean", "john", "le")

    def test_no_surname_left_goes_to_review(self):
        # folding particles with no real surname behind them is a misfire -> review.
        self.check("Maria de la", "review", "maria", "de la")

    def test_expanded_credentials_are_stripped(self):
        # distinctive issuer codes added to the set end the name cleanly.
        self.check("Jane Smith OSCP GPEN", "credential", "jane", "smith")
        self.check("Bob Jones CISSP PMP", "credential", "bob", "jones")
        self.check("Amy Fox CRNA", "credential", "amy", "fox")

    def test_plus_family_credential_rule(self):
        # CompTIA-style certs are caught by the raw '+' so they never collide with
        # the plain word ("security"); the + is the tell.
        n = self.check("John Doe Security+", "credential", "john", "doe")
        self.assertIn("Security+", n.titles)

    def test_conjunction_joined_surnames(self):
        # Spanish y / Portuguese e / Catalan i join two surnames into one unit
        self.check("Jose Garcia y Lopez", "clean", "jose", "garcia y lopez")
        self.check("Maria Garcia e Silva", "clean", "maria", "garcia e silva")
        # an uppercase middle initial is NOT a conjunction
        self.check("John I. Smith", "clean", "john", "smith")

    def test_gov_agency_rejected_but_real_name_safe(self):
        # an agency acronym in a name means it is an org/page, not a person
        self.assertEqual(assay_name("IRS Careers").category, "rejected")
        self.assertEqual(assay_name("FBI Recruiting").category, "rejected")
        # the deliberately-excluded colliders must NOT reject a real person
        self.check("Jane Doe", "clean", "jane", "doe")
        self.check("Dot Williams", "clean", "dot", "williams")

    def test_military_police_ranks_are_front_titles(self):
        # a stripped rank is a title, so the row is 'credential' (like "Dr."), and
        # the name itself comes out clean.
        self.check("Col Jane Reyes", "credential", "jane", "reyes")
        self.check("Sgt Maria Lopez", "credential", "maria", "lopez")
        self.check("Det Robert Brown", "credential", "robert", "brown")
        self.check("Lt Cmdr Amy Fox", "credential", "amy", "fox")   # stacked rank titles

    def test_slug_id_label_surfaces(self):
        rows = coagula_rows([Hit(URL + "john-smith-2", "John Smith - Full Lab"),
                           Hit(URL + "jane-doe-4a2b9c", "Jane Doe - Full Lab")],
                          ["{f}{last}"], "full-lab.com", "Full Lab")
        self.assertIn("disambiguator", rows[0].reason)    # lone digit = custom handle
        self.assertIn("auto-generated", rows[1].reason)   # hash = no custom URL

    def test_nickname_and_pronouns(self):
        n = self.check('Jane "Janie" Smith (She/Her)', "clean", "jane", "smith")
        self.assertEqual((n.other_name, n.pronouns), ("Janie", "She/Her"))

    def test_uncertain_names_go_to_review(self):
        self.check("Smith, John", "review", "john", "smith")
        self.check("John Smith...", "review", "john", "smith")
        self.check("John Smith XQZT", "review", "john", "smith")
        self.check("J. Smith", "review", "j", "smith")

    def test_non_people_are_rejected(self):
        for raw in ("Full Lab Corp", '50+ "John Smith" profiles', "John Smith's Post"):
            with self.subTest(raw):
                self.assertEqual(assay_name(raw).category, "rejected")

    def test_slugs(self):
        for slug, want in {"john-smith-4a2b9c": "clean",
                           "john-smith-md-phd-4a2b9c": "credential",
                           "user-12345": "rejected", "johnsmith": "rejected",
                           "": "rejected"}.items():
            with self.subTest(slug):
                self.assertEqual(assay_slug(slug).category, want)


URL = "https://www.linkedin.com/in/"


class RowTests(unittest.TestCase):
    def row(self, title, slug="x", **kw):
        return coagula_rows([Hit(URL + slug, title, **kw)], ["{first}.{last}"],
                          "full-lab.com", "Full Lab")[0]

    def test_title_separators(self):
        self.assertEqual(solve_title("Jane Doe \u2013 Nurse \u2014 Full Lab | LinkedIn"),
                         ("Jane Doe", "Nurse - Full Lab"))

    def test_middle_name_settled_by_url(self):
        r = self.row("John Michael Smith, MD, PhD - Full Lab", "john-smith-4a2b9c")
        self.assertEqual((r.category, r.parsed_last), ("credential", "smith"))

    def test_three_token_name_outer_two_primary_middle_secondary(self):
        r = self.row("John Michael Smith - Full Lab")
        self.assertEqual((r.category, r.parsed_last), ("clean", "smith"))
        self.assertEqual(r.attempted_emails, "john.smith@full-lab.com")   # outer two
        self.assertIn("john.michaelsmith@full-lab.com", r.alt_emails)     # tagged alt

    def test_encoded_slug(self):
        self.assertEqual(self.row("", "se%C3%A1n-obrien").parsed_first, "sean")

    def test_profile_details(self):
        r = self.row("Jane Doe - Full Lab",
                     snippet="Leads things. \u00b7 Experience: Full Lab \u00b7 "
                             "Education: State University \u00b7 "
                             "500+ connections on LinkedIn. jane@example.com",
                     extensions=("Nashville, Tennessee", "VP Sales", "Full Lab"),
                     source="LinkedIn \u00b7 1.2K+ followers")
        self.assertEqual(
            (r.job_title, r.company, r.location, r.experience, r.education,
             r.followers, r.connections, r.public_email),
            ("VP Sales", "Full Lab", "Nashville, Tennessee", "Full Lab",
             "State University", "1.2K+", "500+", "jane@example.com"))

    def test_headline_only(self):
        r = self.row("Jane Doe - President & CEO at Full Lab")
        self.assertEqual((r.job_title, r.company), ("President & CEO", "Full Lab"))

    def test_text_cut_off_by_google(self):
        r = self.row("Jane Doe - Chief People Officer at ...",
                     snippet="Hello \u00b7 Education: Middle ...")
        self.assertEqual((r.job_title, r.company, r.education),
                         ("Chief People Officer", "", "Middle ..."))
        self.assertEqual(self.row("Jane Doe", snippet="Education: ...").education, "")

    def test_unclear_headline_is_not_guessed(self):
        r = self.row("Jane Doe - Something Else")
        self.assertEqual((r.job_title, r.company), ("", ""))

    def test_sparse_result(self):
        self.assertEqual(distill_ore({"link": URL + "x", "rich_snippet": None}).url,
                         URL + "x")

    def test_review_addresses_are_listed_last(self):
        rows = [self.row("Smith, John - Full Lab"), self.row("Zed Zulu - Full Lab")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "e.txt"
            fix_email_list(rows, path)
            self.assertEqual(path.read_text().split()[0], "zed.zulu@full-lab.com")

    def test_full_run(self):
        item = {"link": URL + "jane-doe", "title": "Jane Doe - Full Lab | LinkedIn",
                "snippet": "=1+1", "position": 1}

        class FakeClient:
            def search(self, params):
                assert (params["hl"], params["gl"]) == ("en", "us")
                return {"organic_results": [item] if params["start"] == 0 else []}

        with tempfile.TemporaryDirectory() as d:
            path = transmute(FakeClient(), "Full Lab", "full-lab.com", ["{first}"], d,
                           sleep_s=0)
            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[0]["about"], "'=1+1")
            raw = json.loads((Path(d) / "linkthief_Full_Lab_raw.json")
                             .read_text(encoding="utf-8"))
            self.assertEqual(raw, [item])


class URLRecoveryTests(unittest.TestCase):
    def test_clean_link_recovered_offline(self):
        self.assertEqual(revive_profile_url({"link": URL + "jane-smith"}),
                         URL + "jane-smith")

    def test_wrapper_param_recovered_offline(self):
        wrapped = {"link": "https://www.google.com/url?sa=t&url="
                   "https%3A%2F%2Fwww.linkedin.com%2Fin%2Fjohn-doe&ved=0a"}
        self.assertEqual(revive_profile_url(wrapped), URL + "john-doe")

    def test_breadcrumb_without_in_recovered_offline(self):
        r = {"link": "https://lnkd.in/goto?q=opaque",
             "displayed_link": "uk.linkedin.com \u203a jane-roe"}
        self.assertEqual(revive_profile_url(r),
                         "https://uk.linkedin.com/in/jane-roe")

    def test_opaque_wrapper_returns_empty_offline(self):
        self.assertEqual(revive_profile_url({"link": "https://x.test/goto?q=token"}),
                         "")

    def test_title_slug_mismatch_flags_review(self):
        r = coagula_rows([Hit(URL + "bob-jones", "Alice Smith - Full Lab")],
                       ["{first}.{last}"], "full-lab.com", "Full Lab")[0]
        self.assertEqual(r.category, "review")
        self.assertIn("mismatch", r.reason)


class SeamFallbackTests(unittest.TestCase):
    def test_hits_via_seam_builds_profiles_and_filters(self):
        import LinkThief as L
        orig = L.orc.divine
        L.orc.divine = lambda q, cfg=None, max_results=100, provider="", on_call=None: [
            {"link": URL + "jane-smith", "title": "Jane Smith - Eng - Full Lab | LinkedIn",
             "snippet": ""},
            {"link": "https://example.com/not-a-profile", "title": "x", "snippet": ""},
        ]
        try:
            hits = L.glean_via_seam("Full Lab", L.orc.OracleConfig())
        finally:
            L.orc.divine = orig
        self.assertEqual(len(hits), 1)          # non-/in/ URL filtered out
        self.assertIn("jane-smith", hits[0].url)
        self.assertEqual(hits[0].title, "Jane Smith - Eng - Full Lab | LinkedIn")


class FanOutTests(unittest.TestCase):
    def test_all_engines_fires_each_provider_and_dedupes(self):
        import LinkThief as L

        class Cfg:   # only available() is used by the fan-out
            def available(self):
                return ["serper", "brave", "duckduckgo"]

        fired = []
        per_provider = {
            "serper": [{"link": URL + "jane-doe", "title": "Jane", "snippet": ""}],
            "brave": [{"link": URL + "jane-doe", "title": "Jane", "snippet": ""},   # dup across engines
                      {"link": URL + "bob-roe", "title": "Bob", "snippet": ""}],
            "duckduckgo": [{"link": URL + "amy-fox", "title": "Amy", "snippet": ""}],
        }

        def fake_divine(q, cfg=None, max_results=100, provider="", on_call=None):
            fired.append(provider)
            return per_provider.get(provider, [])

        orig = L.orc.divine
        L.orc.divine = fake_divine
        try:
            hits = L.glean_via_seam("Full Lab", Cfg(), max_results=0, all_engines=True)
        finally:
            L.orc.divine = orig
        self.assertEqual(fired, ["serper", "brave", "duckduckgo"])   # every keyed engine fired
        urls = sorted(h.url for h in hits)
        self.assertEqual(urls, sorted([URL + "jane-doe", URL + "bob-roe", URL + "amy-fox"]))
        self.assertEqual(len(urls), 3)                               # the cross-engine dup collapsed

    def test_single_mode_uses_one_unforced_pass(self):
        import LinkThief as L
        fired = []

        def fake_divine(q, cfg=None, max_results=100, provider="", on_call=None):
            fired.append(provider)
            return [{"link": URL + "jane-doe", "title": "Jane", "snippet": ""}]

        orig = L.orc.divine
        L.orc.divine = fake_divine
        try:
            hits = L.glean_via_seam("Full Lab", L.orc.OracleConfig(), all_engines=False)
        finally:
            L.orc.divine = orig
        self.assertEqual(fired, [""])        # one pass, provider unforced (first-usable + fallback)
        self.assertEqual(len(hits), 1)


class ObfuscatedTests(unittest.TestCase):
    def row(self, title, slug="x", **kw):
        return coagula_rows([Hit(URL + slug, title, **kw)], ["{first}.{last}"],
                          "full-lab.com", "Full Lab")[0]

    def test_single_initial_surname_is_obfuscated(self):
        self.assertEqual(assay_name("Mark B.").category, "obfuscated")

    def test_raw_title_preserved(self):
        self.assertEqual(self.row("Jane Doe - Full Lab").raw_title,
                         "Jane Doe - Full Lab")

    def test_title_slug_divergence_emits_alternate(self):
        r = self.row("Jake Smith - Full Lab", "jacob-smith")
        self.assertIn("jacob.smith@full-lab.com", r.alt_emails)

    def test_obfuscated_surname_candidates_wired(self):
        import LinkThief as L
        orig = L.azoth.imbibe_name_dict
        L.azoth.imbibe_name_dict = (
            lambda kind, path="": {"blanco": 5} if kind == "surname" else {})
        try:
            r = self.row("Mark B. - Eng - Full Lab", "markblanco1")
        finally:
            L.azoth.imbibe_name_dict = orig
        self.assertEqual(r.category, "obfuscated")
        self.assertIn("blanco", r.name_candidates)
        self.assertIn("mark.blanco@full-lab.com", r.name_candidates)

    def test_encoded_and_decoded_slug_dedup(self):
        rows = coagula_rows(
            [Hit(URL + "patrick-o%e2%80%99keefe", "Patrick O'Keefe - Full Lab"),
             Hit(URL + "patrick-o\u2019keefe", "Patrick O'Keefe - Full Lab")],
            ["{f}{last}"], "full-lab.com", "Full Lab")
        self.assertEqual(len(rows), 1)


class NameRecoverTests(unittest.TestCase):
    def test_path_b_drops_first_name_fragments(self):
        import azoth as nr
        # 'dar' is a dictionary first name AND a prefix of the real first name
        # 'darin'; it must not spawn a bogus 'dar' + 'blanco' candidate.
        cands = nr.revive_candidates(
            "darin", "darblanco", surnames={"blanco": 0}, firstnames={"dar": 0})
        self.assertEqual(cands, [])

    def test_path_b_keeps_genuine_alternate_first_name(self):
        import azoth as nr
        # a real nickname/legal-name split (title 'mike', slug 'michael...') is a
        # genuine alternate and must survive the guard.
        cands = nr.revive_candidates(
            "mike", "michaelsmith", surnames={"smith": 0}, firstnames={"michael": 0})
        self.assertTrue(any(c.first == "michael" and c.surname == "smith"
                            for c in cands))

    def test_digit_hash_suffix_does_not_block_recovery(self):
        import azoth as nr
        # an auto-generated public-ID hash at the back of a mashed slug
        # ('...34sd213g') must not block the surname: recovery cuts at the first
        # digit, since a real name never contains one.
        cands = nr.revive_candidates(
            "fulcanelli", "fulcanellirosetta34sd213g",
            surnames={"rosetta": 0}, firstnames={})
        self.assertTrue(any(c.first == "fulcanelli" and c.surname == "rosetta"
                            for c in cands))

    def test_hex_suffix_recovers_surname(self):
        import azoth as nr
        # the ordinary hyphenated hex suffix ('john-smith-4a2b9c') ends in a letter,
        # so a trailing-digit-only strip missed it; cutting at the first digit works.
        cands = nr.revive_candidates(
            "john", "johnsmith4a2b9c", surnames={"smith": 0}, firstnames={})
        self.assertTrue(any(c.surname == "smith" for c in cands))

    def test_trailing_credential_mash_recovers_surname(self):
        import azoth as nr
        # people append certs/degrees to the end: a no-digit trailing mash that
        # decomposes into known credentials ('phd'+'mba') must not block the
        # surname -- the tail is recognised as stacked credentials, not rejected.
        cands = nr.revive_candidates(
            "john", "johnsmithphdmba", surnames={"smith": 0},
            credentials={"phd", "mba"})
        self.assertTrue(any(c.first == "john" and c.surname == "smith"
                            for c in cands))

    def test_random_trailing_junk_is_still_rejected(self):
        import azoth as nr
        # a trailing run that is NOT a credential decomposition stays rejected, so
        # the credential-tail rule does not turn noise into a false recovery.
        cands = nr.revive_candidates(
            "john", "johnsmithxyzqq", surnames={"smith": 0},
            credentials={"phd", "mba"})
        self.assertEqual(cands, [])


if __name__ == "__main__":
    unittest.main()
