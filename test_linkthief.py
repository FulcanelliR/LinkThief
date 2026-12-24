"""Offline tests. All people are made up. Run: python -m unittest"""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from LinkThief import (Hit, build_rows, classify_name, classify_slug,
                       hit_from_result, parse_title, process, write_email_list)


class NameTests(unittest.TestCase):
    def check(self, raw, category, first, last):
        n = classify_name(raw)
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
        n = classify_name("Dr. John Smith Jr., OSCP, PNPT")
        self.assertEqual(n.titles, ["Dr.", "Jr.", "OSCP", "PNPT"])

    def test_real_names_that_look_like_titles(self):
        self.check("Kim Do", "clean", "kim", "do")
        self.check("Ma Li", "clean", "ma", "li")
        self.check("Yo-Yo Ma", "clean", "yo-yo", "ma")
        self.check("Hon Giac", "clean", "hon", "giac")
        self.check("Jane V", "initial_trunc", "jane", "v")
        self.check("Anh Vo Pa", "review", "anh", "vo pa")

    def test_ordinary_names(self):
        self.check("John Q. Smith", "clean", "john", "smith")
        self.check("Maria de la Cruz", "clean", "maria", "de la cruz")
        self.check("Se\u00e1n O\u2019Brien", "clean", "sean", "obrien")
        self.check("S\u00f8ren \u0141ukasz", "clean", "soren", "lukasz")

    def test_nickname_and_pronouns(self):
        n = self.check('Jane "Janie" Smith (She/Her)', "clean", "jane", "smith")
        self.assertEqual((n.other_name, n.pronouns), ("Janie", "She/Her"))

    def test_uncertain_names_go_to_review(self):
        self.check("Smith, John", "review", "john", "smith")
        self.check("John Smith...", "review", "john", "smith")
        self.check("John Smith XQZT", "review", "john", "smith")
        self.check("J. Smith", "review", "j", "smith")
        self.check("John Michael Smith", "review", "john", "michael smith")

    def test_non_people_are_rejected(self):
        for raw in ("Acme Corp", '50+ "John Smith" profiles', "John Smith's Post"):
            with self.subTest(raw):
                self.assertEqual(classify_name(raw).category, "rejected")

    def test_slugs(self):
        for slug, want in {"john-smith-4a2b9c": "clean",
                           "john-smith-md-phd-4a2b9c": "credential",
                           "user-12345": "rejected", "johnsmith": "rejected",
                           "": "rejected"}.items():
            with self.subTest(slug):
                self.assertEqual(classify_slug(slug).category, want)


URL = "https://www.linkedin.com/in/"


class RowTests(unittest.TestCase):
    def row(self, title, slug="x", **kw):
        return build_rows([Hit(URL + slug, title, **kw)], ["{first}.{last}"],
                          "acme.com", "Acme Corp")[0]

    def test_title_separators(self):
        self.assertEqual(parse_title("Jane Doe \u2013 Nurse \u2014 Acme | LinkedIn"),
                         ("Jane Doe", "Nurse - Acme"))

    def test_middle_name_settled_by_url(self):
        r = self.row("John Michael Smith, MD, PhD - Acme Corp", "john-smith-4a2b9c")
        self.assertEqual((r.category, r.parsed_last), ("credential", "smith"))

    def test_middle_name_unsettled_tries_both(self):
        r = self.row("John Michael Smith - Acme Corp")
        self.assertEqual(r.category, "review")
        self.assertEqual(r.attempted_emails,
                         "john.michaelsmith@acme.com;john.smith@acme.com")

    def test_encoded_slug(self):
        self.assertEqual(self.row("", "se%C3%A1n-obrien").parsed_first, "sean")

    def test_profile_details(self):
        r = self.row("Jane Doe - Acme Corp",
                     snippet="Leads things. \u00b7 Experience: Acme Corp \u00b7 "
                             "Education: State University \u00b7 "
                             "500+ connections on LinkedIn. jane@example.com",
                     extensions=("Nashville, Tennessee", "VP Sales", "Acme Corp"),
                     source="LinkedIn \u00b7 1.2K+ followers")
        self.assertEqual(
            (r.job_title, r.company, r.location, r.experience, r.education,
             r.followers, r.connections, r.public_email),
            ("VP Sales", "Acme Corp", "Nashville, Tennessee", "Acme Corp",
             "State University", "1.2K+", "500+", "jane@example.com"))

    def test_headline_only(self):
        r = self.row("Jane Doe - President & CEO at Acme Corp")
        self.assertEqual((r.job_title, r.company), ("President & CEO", "Acme Corp"))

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
        self.assertEqual(hit_from_result({"link": URL + "x", "rich_snippet": None}).url,
                         URL + "x")

    def test_review_addresses_are_listed_last(self):
        rows = [self.row("Al Aaa Bbb - Acme Corp"), self.row("Zed Zulu - Acme Corp")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "e.txt"
            write_email_list(rows, path)
            self.assertEqual(path.read_text().split()[0], "zed.zulu@acme.com")

    def test_full_run(self):
        item = {"link": URL + "jane-doe", "title": "Jane Doe - Acme Corp | LinkedIn",
                "snippet": "=1+1", "position": 1}

        class FakeClient:
            def search(self, params):
                assert (params["hl"], params["gl"]) == ("en", "us")
                return {"organic_results": [item] if params["start"] == 0 else []}

        with tempfile.TemporaryDirectory() as d:
            path = process(FakeClient(), "Acme Corp", "acme.com", ["{first}"], d,
                           sleep_s=0)
            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[0]["about"], "'=1+1")
            raw = json.loads((Path(d) / "linkthief_Acme_Corp_raw.json")
                             .read_text(encoding="utf-8"))
            self.assertEqual(raw, [item])


if __name__ == "__main__":
    unittest.main()
