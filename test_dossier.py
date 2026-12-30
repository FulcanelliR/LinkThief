"""Hermetic tests for the dossier pass. No network: the seam `divine` and the byte
`fetch` are injected fakes. Run: python -m unittest"""
import tempfile
import unittest
from pathlib import Path

import dossier


class SeniorityTests(unittest.TestCase):
    def test_high_rank_titles_classified(self):
        self.assertEqual(dossier.classify_seniority("Chief Executive Officer"), "C-level")
        self.assertEqual(dossier.classify_seniority("CFO"), "C-level")
        self.assertEqual(dossier.classify_seniority("VP of Sales"), "VP")
        self.assertEqual(dossier.classify_seniority("Founder & CEO"), "C-level")  # CEO wins
        self.assertEqual(dossier.classify_seniority("Director of Engineering"), "Director")
        self.assertEqual(dossier.classify_seniority("Regional Sales Manager"), "Manager")
        self.assertEqual(dossier.classify_seniority("Senior Systems Administrator"), "IT")
        self.assertEqual(dossier.classify_seniority("Network Security Engineer"), "IT")

    def test_rank_and_file_not_flagged(self):
        for t in ("Sales Associate", "Account Executive", "Barista", "Student", ""):
            self.assertEqual(dossier.classify_seniority(t), "", t)


class QueryTests(unittest.TestCase):
    def test_osint_queries_cover_the_dimensions(self):
        q = dossier.osint_queries("Jane Doe", "Full Lab")
        self.assertEqual(set(q), {"talks", "publications", "news_contracts", "social", "github"})
        self.assertIn('"Jane Doe"', q["talks"])
        self.assertIn('"Full Lab"', q["talks"])
        self.assertIn("site:github.com", q["github"])

    def test_extract_github_profiles_only(self):
        osint = {"github": [{"title": "", "link": "https://github.com/janedoe", "snippet": ""},
                            {"title": "", "link": "https://github.com/features/actions", "snippet": ""}],
                 "social": [{"title": "", "link": "https://github.com/jane-d", "snippet": ""}]}
        gh = dossier.extract_github(osint)
        self.assertIn("github.com/janedoe", gh)
        self.assertIn("github.com/jane-d", gh)
        self.assertNotIn("github.com/features", gh)   # not a user profile


class PictureAndRenderTests(unittest.TestCase):
    def test_save_picture_names_file_after_person(self):
        with tempfile.TemporaryDirectory() as d:
            p = dossier.save_picture("https://x/pic.png", "Jane Doe", d, lambda u: b"\x89PNG")
            self.assertTrue(p and Path(p).name == "Jane_Doe.png")
            self.assertEqual(Path(p).read_bytes(), b"\x89PNG")
            # no thumbnail / failed fetch -> None
            self.assertIsNone(dossier.save_picture("", "Jane Doe", d, lambda u: None))
            self.assertIsNone(dossier.save_picture("https://x/p.jpg", "Jane", d, lambda u: None))

    def test_render_marks_unverified(self):
        md = dossier.render_dossier(
            {"name": "Jane Doe", "job_title": "CTO", "company": "Full Lab"},
            "C-level",
            {"talks": [{"title": "Keynote", "link": "https://conf/jane"}]},
            ["github.com/janedoe"], "pics/Jane_Doe.jpg")
        self.assertIn("Jane Doe", md)
        self.assertIn("C-level", md)
        self.assertIn("UNVERIFIED", md)
        self.assertIn("github.com/janedoe", md)


class BuildTests(unittest.TestCase):
    class _Row:
        def __init__(self, first, last, title):
            self.parsed_first, self.parsed_last, self.job_title = first, last, title
            self.company, self.headline = "Full Lab", ""
            self.linkedin_url = "https://linkedin.com/in/%s%s" % (first.lower(), last.lower())

    def test_picture_for_all_dossier_for_seniors_only(self):
        rows = [self._Row("Jane", "Doe", "CTO"),          # senior -> dossier
                self._Row("Bob", "Roe", "Sales Associate")]  # not -> picture only
        thumbs = {r.linkedin_url: "https://x/%s.jpg" % r.parsed_first for r in rows}
        divine = lambda q, cfg, max_results=5: [{"title": "t", "link": "https://github.com/jane", "snippet": "s"}]
        fetch = lambda u: b"\xff\xd8\xff"
        with tempfile.TemporaryDirectory() as d:
            pics, built = dossier.build_dossiers(rows, thumbs, "Full Lab", None, divine, fetch, d)
            self.assertEqual(pics, 2)        # picture attempted/saved for both
            self.assertEqual(built, 1)       # only the CTO got a dossier
            self.assertTrue((Path(d) / "dossiers" / "Jane_Doe.md").is_file())
            self.assertFalse((Path(d) / "dossiers" / "Bob_Roe.md").exists())


class CorrelationTests(unittest.TestCase):
    def test_semantic_profiles_shapes_seam_output(self):
        divine = lambda q, cfg, max_results=8: [
            {"title": "Jane (@jane)", "link": "https://twitter.com/jane", "snippet": "x" * 400},
            {"title": "", "link": "", "snippet": ""}]  # linkless dropped
        out = dossier.semantic_profiles("Jane Doe", "Full Lab", divine, None)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["link"], "https://twitter.com/jane")
        self.assertLessEqual(len(out[0]["snippet"]), 200)
        self.assertEqual(dossier.semantic_profiles("", "x", divine, None), [])

    def test_correlate_filters_hosts_and_scores(self):
        semantic = [
            {"title": "Jane Doe (@jane)", "link": "https://twitter.com/jane",
             "snippet": "Jane Doe at Full Lab"},                       # name+company -> LIKELY
            {"title": "unrelated", "link": "https://example.com/x", "snippet": "no"}]  # not a profile host
        social = [{"title": "", "link": "https://github.com/jane?tab=repos", "snippet": ""}]
        profs = dossier.correlate_profiles("Jane Doe", "Full Lab", semantic, social)
        hosts = {p["host"] for p in profs}
        self.assertIn("twitter.com", hosts)
        self.assertIn("github.com", hosts)
        self.assertFalse(any("example.com" in h for h in hosts))  # non-profile host dropped
        tw = next(p for p in profs if p["host"] == "twitter.com")
        self.assertEqual(tw["confidence"], "LIKELY")
        self.assertEqual(tw["link"], "https://twitter.com/jane")
        gh = next(p for p in profs if p["host"] == "github.com")
        self.assertEqual(gh["link"], "https://github.com/jane")   # ?tab=repos stripped

    def test_og_image_extraction(self):
        self.assertEqual(
            dossier._og_image(b'<meta property="og:image" content="https://x/p.jpg">'),
            "https://x/p.jpg")
        self.assertEqual(
            dossier._og_image('<meta content="https://y/q.png" property="og:image"/>'),
            "https://y/q.png")
        self.assertEqual(dossier._og_image(b"<html>nothing</html>"), "")
        self.assertEqual(dossier._og_image(None), "")


class ReverseImageTests(unittest.TestCase):
    def test_no_key_or_photo_returns_empty(self):
        self.assertEqual(dossier.reverse_image("https://x/p.jpg", ""), [])
        self.assertEqual(dossier.reverse_image("", "KEY"), [])

    def test_lens_parse_when_serpapi_present(self):
        try:
            import serpapi
        except Exception:
            self.skipTest("serpapi not installed")
        from unittest import mock
        with mock.patch.object(serpapi, "Client") as C:
            C.return_value.search.return_value = {"visual_matches": [
                {"title": "Found", "link": "https://a.example/x", "source": "a.example"},
                {"title": "nolink", "link": ""}]}
            out = dossier.reverse_image("https://x/p.jpg", "KEY")
        self.assertEqual(out, [{"title": "Found", "link": "https://a.example/x",
                                "source": "a.example"}])


class PhotoMatchTests(unittest.TestCase):
    def _imagehash_ok(self):
        try:
            import imagehash  # noqa: F401
            from PIL import Image  # noqa: F401
            return True
        except Exception:
            return False

    def test_photo_same_none_without_dep_or_bad_bytes(self):
        if not self._imagehash_ok():
            self.assertIsNone(dossier.photo_same(b"junk", b"junk"))
        else:
            self.assertIsNone(dossier.photo_same(b"not-an-image", b"also-not"))

    def test_photo_same_true_for_identical_images(self):
        if not self._imagehash_ok():
            self.skipTest("imagehash/Pillow not installed")
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (16, 16), (123, 200, 50)).save(buf, "PNG")
        data = buf.getvalue()
        self.assertTrue(dossier.photo_same(data, data))

    def test_confirm_by_photo_noop_without_seed(self):
        profiles = [{"link": "https://twitter.com/j", "host": "twitter.com", "confidence": "WEAK"}]
        dossier.confirm_by_photo(profiles, None, lambda u: b"")
        self.assertEqual(profiles[0]["confidence"], "WEAK")


if __name__ == "__main__":
    unittest.main()
