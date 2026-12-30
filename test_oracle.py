"""Offline tests for the shared search-provider seam. No network, no SearXNG
instance, no live keys.

Covers config/order resolution, the Google-operator translation, provider
routing/fallback, each provider adapter's request contract + response mapping
(through a fake `requests`), and the prime-seeded Brave pacing interval.

This file is vendored verbatim into each tool. Run: python -m unittest
"""
import unittest

import oracle as orc


QUERY = 'site:linkedin.com/in "Acme"'

_ALL_KEYS = ("serpapi_key", "tavily_key", "brave_key", "searxng_url",
             "serper_key", "exa_key", "parallel_key", "firecrawl_key",
             "tinyfish_key")


def _only(**keys):
    """An OracleConfig with ONLY the named keys set, so available() is
    deterministic no matter which keys live in the test host's environment."""
    cfg = orc.OracleConfig(**keys)
    for attr in _ALL_KEYS:
        if attr not in keys:
            setattr(cfg, attr, "")
    return cfg


class FakeResp:
    def __init__(self, payload, status=200, headers=None):
        self._payload = payload
        self.status_code = status
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeRequests:
    """Stands in for the `requests` module. Records the last call and returns one
    canned payload. GET and POST share a single handler."""

    def __init__(self, payload):
        self.payload = payload
        self.last = {}

    def _record(self, method, url, **kw):
        self.last = {"method": method, "url": url, **kw}
        return FakeResp(self.payload)

    def get(self, url, **kw):
        return self._record("GET", url, **kw)

    def post(self, url, **kw):
        return self._record("POST", url, **kw)


class ConfigTests(unittest.TestCase):
    def test_available_reflects_keys_and_order(self):
        cfg = _only(serpapi_key="s", tavily_key="t")
        # duckduckgo is keyless so always present; brave/searxng absent
        self.assertEqual(cfg.available(), ["serpapi", "tavily", "duckduckgo"])
        self.assertEqual(orc.active_oracle(cfg), "serpapi")

    def test_no_serpapi_promotes_tavily(self):
        cfg = _only(tavily_key="t", brave_key="b")
        self.assertEqual(orc.active_oracle(cfg), "tavily")

    def test_custom_order(self):
        cfg = _only(serpapi_key="s", tavily_key="t")
        cfg.order = ("tavily", "serpapi")
        self.assertEqual(orc.active_oracle(cfg), "tavily")

    def test_keyless_only_is_duckduckgo(self):
        self.assertEqual(_only().available(), ["duckduckgo"])

    def test_new_providers_available_when_keyed(self):
        cfg = _only(serper_key="k", exa_key="k", parallel_key="k",
                    firecrawl_key="k", tinyfish_key="k")
        for p in ("serper", "exa", "parallel", "firecrawl", "tinyfish"):
            self.assertIn(p, cfg.available())

    def test_default_order_and_registry_agree(self):
        for p in ("serpapi", "serper", "tavily", "brave", "exa", "parallel",
                  "firecrawl", "tinyfish", "duckduckgo", "searxng"):
            self.assertIn(p, orc.DEFAULT_ORACLES)
            self.assertIn(p, orc._ORACLES)


class TranslateTests(unittest.TestCase):
    def test_site_becomes_include_domains(self):
        q, domains = orc.divine_translate('site:acme.com filetype:pdf "report"')
        self.assertEqual(domains, ["acme.com"])
        self.assertNotIn("site:", q)
        self.assertNotIn("filetype:", q)
        self.assertIn("pdf", q)
        self.assertIn("report", q)
        self.assertNotIn('"', q)          # exact-match quotes stripped for neural providers

    def test_no_operators_passthrough(self):
        q, domains = orc.divine_translate('"Acme Corp" breach')
        self.assertEqual(domains, [])
        self.assertIn("Acme Corp", q)     # terms kept
        self.assertNotIn('"', q)          # surrounding quotes dropped


class RoutingTests(unittest.TestCase):
    def _swap(self, mapping):
        self._orig = dict(orc._ORACLES)
        orc._ORACLES.update(mapping)

    def tearDown(self):
        if hasattr(self, "_orig"):
            orc._ORACLES.clear()
            orc._ORACLES.update(self._orig)

    def test_fallback_on_error_not_on_empty(self):
        calls = []
        self._swap({
            "serpapi": lambda q, c, n: (calls.append("serpapi"), (False, []))[1],
            "tavily": lambda q, c, n: (calls.append("tavily"), (True, [{"link": "u"}]))[1],
        })
        cfg = _only(serpapi_key="s", tavily_key="t")
        cfg.order = ("serpapi", "tavily")
        metered = []
        out = orc.divine("q", cfg, on_call=lambda name, k: metered.append(name))
        self.assertEqual(out, [{"link": "u"}])
        self.assertEqual(calls, ["serpapi", "tavily"])   # errored serpapi -> tavily
        self.assertEqual(metered, ["tavily"])            # only the real call metered

    def test_legit_empty_stops_chain(self):
        calls = []
        self._swap({
            "serpapi": lambda q, c, n: (calls.append("serpapi"), (True, []))[1],
            "tavily": lambda q, c, n: (calls.append("tavily"), (True, [{"link": "u"}]))[1],
        })
        cfg = _only(serpapi_key="s", tavily_key="t")
        cfg.order = ("serpapi", "tavily")
        out = orc.divine("q", cfg)
        self.assertEqual(out, [])            # serpapi ran fine but empty -> no fallback
        self.assertEqual(calls, ["serpapi"])

    def test_forced_provider(self):
        calls = []
        self._swap({"tavily": lambda q, c, n: (calls.append("tavily"), (True, [{"link": "u"}]))[1]})
        cfg = _only(serpapi_key="s", tavily_key="t")
        out = orc.divine("q", cfg, provider="tavily")
        self.assertEqual((out, calls), ([{"link": "u"}], ["tavily"]))


class AdapterTests(unittest.TestCase):
    def run_provider(self, provider, key_attr, payload, max_results=20):
        fake = FakeRequests(payload)
        orig = orc.requests
        orc.requests = fake
        try:
            cfg = _only(**{key_attr: "TEST-KEY"})
            results = orc.divine(QUERY, cfg, max_results=max_results,
                                provider=provider)
        finally:
            orc.requests = orig
        return results, fake.last

    def test_serper(self):
        payload = {"organic": [
            {"link": "https://x/a", "title": "A", "snippet": "sa"},
            {"title": "no link dropped"}]}
        res, last = self.run_provider("serper", "serper_key", payload)
        self.assertEqual(res, [orc._norm("https://x/a", "A", "sa")])
        self.assertEqual(last["url"], "https://google.serper.dev/search")
        self.assertEqual(last["headers"]["X-API-KEY"], "TEST-KEY")
        self.assertEqual(last["json"]["q"], QUERY)   # site: passed through intact

    def test_exa_highlights_join(self):
        payload = {"results": [
            {"url": "https://x/a", "title": "A", "highlights": ["h1", "h2"]},
            {"title": "no url dropped"}]}
        res, last = self.run_provider("exa", "exa_key", payload)
        self.assertEqual(res, [orc._norm("https://x/a", "A", "h1 h2")])
        self.assertEqual(last["url"], "https://api.exa.ai/search")
        self.assertEqual(last["headers"]["x-api-key"], "TEST-KEY")
        self.assertEqual(last["json"]["includeDomains"], ["linkedin.com"])

    def test_parallel_excerpts_join(self):
        payload = {"results": [
            {"url": "https://x/a", "title": "A", "excerpts": ["e1", "e2"]}]}
        res, last = self.run_provider("parallel", "parallel_key", payload)
        self.assertEqual(res, [orc._norm("https://x/a", "A", "e1 e2")])
        self.assertEqual(last["url"], "https://api.parallel.ai/v1/search")
        self.assertEqual(last["headers"]["x-api-key"], "TEST-KEY")
        self.assertEqual(last["json"]["search_queries"], ["Acme"])   # quotes stripped
        self.assertEqual(last["json"]["advanced_settings"]["max_results"], 20)

    def test_firecrawl_data_web(self):
        payload = {"success": True, "data": {"web": [
            {"url": "https://x/a", "title": "A", "description": "d"}]}}
        res, last = self.run_provider("firecrawl", "firecrawl_key", payload)
        self.assertEqual(res, [orc._norm("https://x/a", "A", "d")])
        self.assertEqual(last["url"], "https://api.firecrawl.dev/v2/search")
        self.assertEqual(last["headers"]["Authorization"], "Bearer TEST-KEY")
        self.assertEqual(last["json"]["sources"], ["web"])

    def test_tinyfish(self):
        payload = {"results": [
            {"url": "https://x/a", "title": "A", "snippet": "s", "site_name": "x"}],
            "total_results": 1}
        res, last = self.run_provider("tinyfish", "tinyfish_key", payload)
        self.assertEqual(res, [orc._norm("https://x/a", "A", "s")])
        self.assertEqual(last["url"], "https://api.search.tinyfish.ai/")
        self.assertEqual(last["headers"]["X-API-Key"], "TEST-KEY")
        self.assertEqual(last["params"]["include_domains"], "linkedin.com")

    def test_missing_key_is_unavailable_not_crash(self):
        # No key -> provider returns (False, []); forced single provider yields [].
        fake = FakeRequests({})
        cfg = _only()            # every key forced empty
        orig = orc.requests
        orc.requests = fake
        try:
            self.assertEqual(orc.divine(QUERY, cfg, provider="exa"), [])
        finally:
            orc.requests = orig
        self.assertEqual(fake.last, {})   # never called the network

    def test_serper_paginates_with_num_le_10(self):
        # serper free tier 400s on num>10, so the adapter must request num<=10 and
        # page through (1-based) to reach max_results.
        class PagingFake:
            def __init__(self):
                self.calls = []

            def post(self, url, **kw):
                page = kw["json"]["page"]
                self.calls.append((kw["json"]["num"], page))
                organic = ([{"link": f"https://x/p{page}n{j}", "title": "t",
                             "snippet": "s"} for j in range(10)]
                           if page <= 2 else [])
                payload = {"organic": organic}

                class R:
                    status_code = 200
                    headers = {}

                    def raise_for_status(self):
                        pass

                    def json(self):
                        return payload
                return R()

        fake = PagingFake()
        orig = orc.requests
        orc.requests = fake
        try:
            cfg = _only(serper_key="K")
            res = orc.divine("q", cfg, max_results=25, provider="serper")
        finally:
            orc.requests = orig
        self.assertTrue(all(num <= 10 for num, _ in fake.calls))   # never num>10
        self.assertEqual([p for _, p in fake.calls], [1, 2, 3])    # 1-based pages
        self.assertEqual(len(res), 20)   # pages 1+2 full, page 3 empty stops it

    def test_tinyfish_paginates_zero_based(self):
        # tinyfish has no count param; its `page` is zero-based (max 10), so the
        # adapter pages through to max_results and stops on a page adding nothing.
        class PagingFake:
            def __init__(self):
                self.pages = []

            def get(self, url, **kw):
                page = kw["params"]["page"]
                self.pages.append(page)
                results = ([{"url": f"https://x/p{page}n{j}", "title": "t",
                             "snippet": "s"} for j in range(10)]
                           if page <= 1 else [])
                payload = {"results": results, "total_results": 20, "page": page}

                class R:
                    status_code = 200
                    headers = {}

                    def raise_for_status(self):
                        pass

                    def json(self):
                        return payload
                return R()

        fake = PagingFake()
        orig = orc.requests
        orc.requests = fake
        try:
            cfg = _only(tinyfish_key="K")
            res = orc.divine("q", cfg, max_results=25, provider="tinyfish")
        finally:
            orc.requests = orig
        self.assertEqual(fake.pages[:3], [0, 1, 2])   # zero-based paging
        self.assertEqual(len(res), 20)   # pages 0+1 full (10 each), page 2 empty stops it


class BraveIntervalTests(unittest.TestCase):
    def test_interval_in_prime_seeded_range_and_3dp(self):
        for _ in range(200):
            v = orc._brave_interval()
            self.assertGreaterEqual(v, 1.037)
            self.assertLessEqual(v, 1.073)
            self.assertEqual(round(v, 3), v)   # quantized to 3 decimals


if __name__ == "__main__":
    unittest.main()
