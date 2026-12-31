"""Offline regression coverage of the production admission and validation path."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import evidence, hybrid, limits, provider, rules
from app.main import app
from app.schemas import AnalysisRequest, AnalysisResponse, ModelFinding
from tests.fixtures import FIXTURES, HOLDOUT, ROUND_A, ROUND_B, verify_fixture
from tests.test_analysis import SAMPLE
from tests.test_hybrid import _cand_finding, _candidate, _model_candidates_for_fixture
from tests.test_reliability import success


class HybridFailures(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.now = 5000
        self.db = limits.Ledger(Path(directory) / "usage.db", clock=lambda: self.now)
        self.enterContext(patch.object(limits, "ledger", self.db))
        self.enterContext(patch.dict(os.environ, BR_PRIMARY_PROVIDER="groq", GROQ_API_KEY="offline-only-key", BR_GEMINI_VERIFIED="0"))
        self.post = self.enterContext(patch("httpx.AsyncClient.post"))
        self.reserve = self.enterContext(patch.object(self.db, "reserve", wraps=self.db.reserve))

    async def submit(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://localhost") as client:
            return await client.request("POST", "/api/analyze", json={"text": SAMPLE})

    async def test_first_rejection_survives_cooldown_then_manual_retry(self):
        valid = _model_candidates_for_fixture("sample")
        missing = valid.model_copy(deep=True)
        missing.findings.pop()
        self.post.side_effect = [success(content=x.model_dump_json()) for x in (missing, valid)]
        with self.assertLogs("briefready", level="WARNING") as captured:
            response = await self.submit()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["code"], "invalid_analysis")
        self.assertNotIn("readiness", response.json())
        self.assertEqual(response.headers["retry-after"], "61")
        self.assertEqual(response.json()["retry_after_seconds"], 61)
        self.assertIn("stage=reconcile", captured.output[0])
        self.assertIn("category=missing_review", captured.output[0])
        self.assertIn("correction=skipped", captured.output[1])
        self.assertEqual(self.reserve.call_count, 1)
        self.assertEqual(self.post.await_count, 1)
        self.now += 60
        self.assertEqual((await self.submit()).status_code, 429)
        self.assertEqual(self.post.await_count, 1)
        self.now += 1
        result = await self.submit()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["readiness"]["confirmed"], 2)
        self.assertEqual(self.post.await_count, 2)

    async def test_vague_design_overclaim_is_reconciled_in_one_call(self):
        candidate = _model_candidates_for_fixture("sample")
        design = next(f for f in candidate.findings if f.id == "design")
        design.status, design.value = "confirmed", "modern"
        self.post.return_value = success(content=candidate.model_dump_json())
        response = await self.submit()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post.await_count, 1)
        data = response.json()
        self.assertEqual(data["readiness"], {"confirmed": 2, "total": 6, "percent": 33.3})
        findings = {f["id"]: f for f in data["findings"]}
        self.assertEqual({k for k, f in findings.items() if f["status"] == "confirmed"},
                         {"page_count", "logo_provider"})
        self.assertEqual(findings["design"]["status"], "unclear")
        self.assertIsNone(findings["design"]["value"])
        start = SAMPLE.index("modern")
        self.assertEqual(findings["design"]["evidence"],
                         [{"quote": "modern", "start": start, "end": start + 6}])
        self.assertIn(["design"], [q["finding_ids"] for q in data["questions"]])

    async def test_overbroad_case1_sample_output_is_reconciled_offline(self):
        candidate = _candidate("website", [
            _cand_finding("page_names", "missing", None, []),
            _cand_finding("design", "confirmed", "modern", ["Make a modern five-page website"]),
            _cand_finding("first_draft", "unclear", None, [
                "Make a modern five-page website by January 20.", "by January 20",
            ]),
            _cand_finding("approval", "missing", None, []),
        ])
        self.post.return_value = success(content=candidate.model_dump_json())
        response = await self.submit()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post.await_count, 1)
        data = response.json()
        self.assertEqual(data["readiness"], {"confirmed": 2, "total": 6, "percent": 33.3})
        findings = {f["id"]: f for f in data["findings"]}
        self.assertEqual(findings["design"]["status"], "unclear")
        self.assertIsNone(findings["design"]["value"])
        self.assertEqual(findings["design"]["evidence"], [{"quote": "modern", "start": 7, "end": 13}])
        self.assertIn(["design"], [q["finding_ids"] for q in data["questions"]])
        verify_fixture("sample", AnalysisResponse.model_validate(data))

    async def test_ambiguous_normalized_quote_returns_502_sanitized(self):
        text = "Make a modern 3-page website. I’ll send assets and I’ll provide the logo."
        candidate = _candidate("website", [
            _cand_finding("page_names", "missing", None, []),
            _cand_finding("design", "unclear", None, ["modern"]),
            _cand_finding("logo_provider", "confirmed", "Client", ["I'll"]),
            _cand_finding("first_draft", "missing", None, []),
            _cand_finding("approval", "missing", None, []),
        ])
        self.post.return_value = success(content=candidate.model_dump_json())
        with self.assertLogs("briefready", level="WARNING") as captured:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://localhost") as client:
                response = await client.request("POST", "/api/analyze", json={"text": text})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["code"], "invalid_analysis")
        self.assertIn("category=ambiguous_quote", captured.output[0])
        combined = str(captured.output) + response.text
        for private in (text, "I’ll", "I'll"):
            self.assertNotIn(private, combined)

    async def test_private_rejection_categories(self):
        fake = _model_candidates_for_fixture("sample")
        fake.findings[1].quotes = ["private-model-output"]
        bad_shape = _model_candidates_for_fixture("sample")
        bad_shape.findings[1].value = "private-model-output"
        overclaim = _model_candidates_for_fixture("sample")
        design = next(f for f in overclaim.findings if f.id == "design")
        design.status, design.value, design.quotes = "confirmed", "modern", ["modern", "sleek"]
        for content, category in [
            ("private-model-output", "invalid_json"),
            ('{"private-model-output":"secret"}', "candidate_schema"),
            (fake.model_dump_json(), "unsupported_quote"),
            (bad_shape.model_dump_json(), "unresolved_with_value"),
            (overclaim.model_dump_json(), "unsupported_quote"),
            ('{"x":1,"x":2}', "duplicate_json_key"),
        ]:
            with self.subTest(category=category):
                self.now += 86401
                self.post.return_value = success(content=content)
                with self.assertLogs("briefready") as captured:
                    r = await self.submit()
                self.assertEqual(r.status_code, 502)
                self.assertIn("category=" + category, captured.output[0])
                combined = str(captured.output) + r.text
                for private in ("private-model-output", "offline-only-key", SAMPLE):
                    self.assertNotIn(private, combined)
        self.assertEqual(self.post.await_count, 6)
        self.assertEqual(self.reserve.call_count, 6)

    async def test_delay_accounts_for_longer_client_limit(self):
        self.post.return_value = success(content="{")
        with patch.dict(os.environ, BR_CLIENT_DAY="1"), self.assertLogs("briefready"):
            r = await self.submit()
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["retry_after_seconds"], 86400)
        self.assertEqual(self.post.await_count, 1)

    async def test_busy_slot_counts_dispatched_calls(self):
        async def respond(*args, **kwargs):
            with self.assertRaises(provider.RateLimited):
                with self.db.admit("other"):
                    self.fail("Active provider call lost its slot")
            return success(content=_model_candidates_for_fixture("sample").model_dump_json())
        self.post.side_effect = respond
        self.assertEqual((await self.submit()).status_code, 200)


class UnfamiliarRequests(unittest.TestCase):
    def test_generic_and_specific_design_evidence(self):
        for quotes, expected in [
            (["Clean and elegant"], "unclear"),
            (["minimal", "sleek"], "unclear"),
            (["navy background with ivory text"], "confirmed"),
            (["modern", "use #124578 for headings"], "confirmed"),
        ]:
            with self.subTest(quotes=quotes):
                text = "A gallery website. " + ". ".join(quotes) + "."
                observations = rules.extract_website(text)
                candidate = _candidate("website", [
                    _cand_finding(key, "confirmed", " ".join(quotes), quotes)
                    if key == "design" else _cand_finding(key, "missing", None, [])
                    for key in hybrid.requested_ids(observations)
                ])
                result = hybrid.reconcile(AnalysisRequest(text=text), observations, candidate)
                design = next(f for f in result.findings if f.id == "design")
                self.assertEqual(design.status, expected)
                confirmed = expected == "confirmed"
                self.assertEqual(design.value, " ".join(quotes) if confirmed else None)
                self.assertEqual(result.readiness.confirmed, int(confirmed))
                self.assertEqual(any("design" in q.finding_ids for q in result.questions), not confirmed)
                self.assertTrue(set(quotes) <= {e.quote for e in design.evidence})
                for e in design.evidence:
                    self.assertEqual(text[e.start:e.end], e.quote)

    def test_range_and_calendar_month_survive_full_reconciliation(self):
        for scope in ("4-5 pages", "four or five pages", "6 to 9 pages"):
            text = f"🌿 A museum website with {scope}. Initial preview by May 6."
            observed = rules.extract_website(text)
            candidate = _candidate("website", [
                _cand_finding(key, "missing", None, []) for key in hybrid.requested_ids(observed)
            ])
            result = hybrid.reconcile(AnalysisRequest(text=text), observed, candidate)
            findings = {item.id: item for item in result.findings}
            self.assertEqual(findings["page_count"].status, "unclear")
            self.assertEqual(findings["page_names"].status, "unclear")
            self.assertEqual(findings["first_draft"].value, "May 6")
            self.assertEqual(result.readiness.confirmed, 1)
            encoded = text.encode("utf-16-le")
            for item in result.findings:
                for span in item.evidence:
                    self.assertEqual(encoded[span.start*2:span.end*2].decode("utf-16-le"), span.quote)

    def test_tentative_month_is_not_a_commitment(self):
        text = "A florist site. We may provide the first draft by May 6."
        self.assertNotEqual(rules.extract_website(text)["first_draft"].state, "verified")

    def test_generic_adjectives_in_wider_clauses_downgrade_with_focused_spans(self):
        cases = [
            ("Make a professional 4-page website by March 14.",
             ["Make a professional 4-page website"], "professional", ["professional"]),
            (FIXTURES["studio_4of6"].text,
             ["Keep the style clean."], "clean", ["clean"]),
            (HOLDOUT["archive"].text,
             ["Make a sleek 7-page website for a film archive."], "sleek", ["sleek"]),
            ("Build a fresh, contemporary, and polished site.",
             ["Build a fresh, contemporary, and polished site."],
             "fresh, contemporary, and polished", ["fresh, contemporary, and polished"]),
            ("Redesign our existing website to look modern by May 10.",
             ["Redesign our existing website to look modern by May 10."], "modern", ["modern"]),
            ("🎨 Build a professional 4-page website by March 14.",
             ["🎨 Build a professional 4-page website"], "professional", ["professional"]),
        ]
        for text, quotes, value, expected_quotes in cases:
            with self.subTest(text=text):
                obs = rules.extract_website(text)
                cand = _candidate("website", [
                    _cand_finding("design", "confirmed", value, quotes) if key == "design"
                    else _cand_finding(key, "missing", None, [])
                    for key in hybrid.requested_ids(obs)
                ])
                result = hybrid.reconcile(AnalysisRequest(text=text), obs, cand)
                design = next(f for f in result.findings if f.id == "design")
                self.assertEqual(design.status, "unclear")
                self.assertIsNone(design.value)
                self.assertEqual([e.quote for e in design.evidence], expected_quotes)
                encoded = text.encode("utf-16-le")
                for span in design.evidence:
                    self.assertEqual(encoded[2 * span.start:2 * span.end].decode("utf-16-le"), span.quote)
                self.assertTrue(any(q.finding_ids == ["design"] for q in result.questions))
                expected_confirmed = sum(1 for k, o in obs.items() if k != "design" and o.state == "verified")
                self.assertEqual(result.readiness.confirmed, expected_confirmed)

    def test_mixed_vague_and_concrete_design_requirements(self):
        confirmable = [
            ("Make a modern 5-page website using #223344 for headings.",
             "Modern style with #223344 headings",
             ["Make a modern 5-page website using #223344 for headings."],
             ["Make a modern 5-page website using #223344 for headings"]),
            ("Make a modern 5-page website by January 20. Use #223344 for headings.",
             "Modern style with #223344 headings",
             ["Make a modern 5-page website by January 20.", "Use #223344 for headings"],
             ["modern", "Use #223344 for headings"]),
            ("Keep it clean and professional, following our attached Figma file and navy background with ivory text.",
             "Attached Figma file; navy background with ivory text",
             ["Keep it clean and professional, following our attached Figma file and navy background with ivory text."],
             ["Keep it clean and professional, following our attached Figma file and navy background with ivory text"]),
            ("Build a modern site matching https://example.com/studio with Playfair Display headings and a 2-column card grid.",
             "Match https://example.com/studio with Playfair Display and 2-column card grid",
             ["Build a modern site matching https://example.com/studio with Playfair Display headings and a 2-column card grid."],
             ["Build a modern site matching https://example.com/studio with Playfair Display headings and a 2-column card grid"]),
            ("Avoid red text; use #1B4332 headers on cream background.",
             "#1B4332 headers on cream background",
             ["Avoid red text; use #1B4332 headers on cream background."],
             ["Avoid red text", "use #1B4332 headers on cream background"]),
        ]
        for text, value, quotes, expected_quotes in confirmable:
            with self.subTest(confirmable=text):
                obs = rules.extract_website(text)
                cand = _candidate("website", [
                    _cand_finding("design", "confirmed", value, quotes) if key == "design"
                    else _cand_finding(key, "missing", None, [])
                    for key in hybrid.requested_ids(obs)
                ])
                result = hybrid.reconcile(AnalysisRequest(text=text), obs, cand)
                design = next(f for f in result.findings if f.id == "design")
                self.assertEqual(design.status, "confirmed")
                self.assertEqual(design.value, value)
                self.assertEqual([e.quote for e in design.evidence], expected_quotes)
                self.assertFalse(any("design" in q.finding_ids for q in result.questions))

        downgraded = [
            ("Make a modern 5-page website. Use #223344 for headings.",
             "modern", ["Make a modern 5-page website"], ["modern"]),
            ("Make a modern 5-page website using #223344 for headings.",
             "modern", ["Make a modern 5-page website using #223344 for headings."],
             ["Make a modern 5-page website using #223344 for headings"]),
            ("We won't use #223344 for headings.",
             "#223344 headings", ["We won't use #223344 for headings."],
             ["We won't use #223344 for headings"]),
            ("Maybe use #223344 for headings.",
             "#223344 headings", ["Maybe use #223344 for headings."],
             ["Maybe use #223344 for headings"]),
            ("We don't have brand guidelines yet.",
             "Brand guidelines", ["We don't have brand guidelines yet."],
             ["We don't have brand guidelines yet"]),
            ("We'll send our Figma link later.",
             "Figma link", ["We'll send our Figma link later."],
             ["We'll send our Figma link later"]),
        ]
        for text, value, quotes, expected_quotes in downgraded:
            with self.subTest(downgraded=text):
                obs = rules.extract_website(text)
                cand = _candidate("website", [
                    _cand_finding("design", "confirmed", value, quotes) if key == "design"
                    else _cand_finding(key, "missing", None, [])
                    for key in hybrid.requested_ids(obs)
                ])
                result = hybrid.reconcile(AnalysisRequest(text=text), obs, cand)
                design = next(f for f in result.findings if f.id == "design")
                self.assertEqual(design.status, "unclear")
                self.assertIsNone(design.value)
                self.assertEqual([e.quote for e in design.evidence], expected_quotes)
                self.assertTrue(any(q.finding_ids == ["design"] for q in result.questions))

        # Unrelated and fabricated quotes still fail closed.
        sample_obs = rules.extract_website(SAMPLE)
        with self.assertRaises(hybrid.ReviewError):
            hybrid.reconcile(AnalysisRequest(text=SAMPLE), sample_obs, _candidate("website", [
                _cand_finding("design", "confirmed", "modern", ["five-page"]) if key == "design"
                else _cand_finding(key, "missing", None, [])
                for key in hybrid.requested_ids(sample_obs)
            ]))
        with self.assertRaisesRegex(hybrid.ReviewError, "exact substrings"):
            hybrid.reconcile(AnalysisRequest(text=SAMPLE), sample_obs, _candidate("website", [
                _cand_finding("design", "confirmed", "#999999", ["#999999"]) if key == "design"
                else _cand_finding(key, "missing", None, [])
                for key in hybrid.requested_ids(sample_obs)
            ]))

    def test_orchard_color_code_and_overbroad_quote_stay_exact(self):
        spec = HOLDOUT["orchard"]
        for quotes in (
            ["Use #223344 for headings"],
            ["We need a website for our orchard with 4-5 pages. Use #223344 for headings."],
        ):
            with self.subTest(quotes=quotes):
                obs = rules.extract_website(spec.text)
                cand = _candidate("website", [
                    _cand_finding("design", "confirmed", "#223344 for headings", quotes) if key == "design"
                    else _cand_finding(key, "missing", None, [])
                    for key in hybrid.requested_ids(obs)
                ])
                result = hybrid.reconcile(AnalysisRequest(text=spec.text), obs, cand)
                verify_fixture("orchard", result)
                design = next(f for f in result.findings if f.id == "design")
                self.assertEqual([(s.start, s.end, s.quote) for s in design.evidence],
                                 [(50, 74, "Use #223344 for headings")])

    def test_all_canonical_and_unseen_fixtures_survive_overbroad_design_claims(self):
        overbroad = {
            "sample": ("modern", ["Make a modern five-page website"]),
            "simple": ("modern", ["Make it modern and have it ready by January 20."]),
            "conflict": ("reference websites", ["Please follow the style of the reference websites we'll send you."]),
            "studio_4of6": ("clean", ["Keep the style clean."]),
            "archive": ("sleek", ["Make a sleek 7-page website for a film archive."]),
        }
        names = (*ROUND_A, *(n for n in ROUND_B if n not in ROUND_A), *HOLDOUT)
        for name in names:
            with self.subTest(fixture=name):
                spec = HOLDOUT[name] if name in HOLDOUT else FIXTURES[name]
                obs = rules.extract_website(spec.text) if spec.mode != "general" else None
                if name in HOLDOUT:
                    style = (("unclear", None, ["sleek"]) if name == "archive" else
                             ("confirmed", "#223344 headings", ["Use #223344 for headings"]))
                    cand = _candidate("website", [
                        _cand_finding(k, *style) if k == "design" else _cand_finding(k, "missing", None, [])
                        for k in hybrid.requested_ids(obs)
                    ])
                else:
                    cand = _model_candidates_for_fixture(name)
                if name in overbroad:
                    value, quotes = overbroad[name]
                    for item in cand.findings:
                        if item.id == "design":
                            item.status, item.value, item.quotes = "confirmed", value, quotes
                result = hybrid.reconcile(AnalysisRequest(text=spec.text, mode=spec.mode), obs, cand)
                verify_fixture(name, result)

    def test_simple_cafe_unicode_typography_and_exact_original_spans(self):
        simple = FIXTURES["simple"].text
        # Exact original source substrings recovered from harmless typography variants.
        self.assertEqual(
            evidence.resolve_quote(simple, "I'll provide the logo"),
            "I\u2019ll provide the logo",
        )
        self.assertEqual(
            evidence.resolve_quote(simple, "three-page website for my cafe\u0301"),
            "three-page website for my caf\u00e9",
        )
        # Reverse NFC quote against NFD source returns original NFD source substring.
        nfd_source = "Build a 3-page site for my cafe\u0301. I\u2019ll provide the logo."
        self.assertEqual(
            evidence.resolve_quote(nfd_source, "my caf\u00e9"),
            "my cafe\u0301",
        )
        # Curly vs straight double quotes, typographic hyphen/en-dash, NBSP.
        typo_source = "Use \u201cforest\u2011green\u201d with 4\u20135\u00a0pages."
        self.assertEqual(
            evidence.resolve_quote(typo_source, 'Use "forest-green" with 4-5 pages.'),
            typo_source,
        )
        # End-to-end reconcile + counterevidence on actual SIMPLE café fixture.
        obs = rules.extract_website(simple)
        cand = _candidate("website", [
            _cand_finding("design", "unclear", None, ["modern"]),
            _cand_finding("first_draft", "unclear", None, ["by January 20"]),
            _cand_finding("approval", "missing", None, []),
        ], counterevidence=[
            {"id": "logo_provider", "quotes": ["I'll provide the logo"], "reason": "Typography echo"},
        ])
        result = hybrid.reconcile(AnalysisRequest(text=simple), obs, cand)
        verify_fixture("simple", result)
        logo = next(f for f in result.findings if f.id == "logo_provider")
        self.assertEqual(logo.evidence[0].quote, "I\u2019ll provide the logo")
        # Direct review() path also restores exact original substring.
        reviewed = evidence.review(simple, [
            ModelFinding(
                id="logo_provider", label="Logo Provider", status="confirmed",
                value="Client", quotes=["I'll provide the logo"], reason="ok",
            ),
        ], True)
        self.assertEqual(reviewed[0].evidence[0].quote, "I\u2019ll provide the logo")
        # Exact verbatim match takes precedence over normalized equivalent.
        mixed = "Use 'modern' or \u2018modern\u2019 style."
        self.assertEqual(evidence.resolve_quote(mixed, "'modern'"), "'modern'")

    def test_ambiguous_normalized_quotes_rejected_unless_unique(self):
        repeated_apo = "I\u2019ll send copy and I\u2019ll provide the logo."
        with self.assertRaises(evidence.EvidenceError) as err:
            evidence.resolve_quote(repeated_apo, "I'll")
        self.assertEqual(err.exception.category, "ambiguous_quote")

        repeated_cafe = "Our Caf\u00e9 menu and second Caf\u00e9 location."
        with self.assertRaises(evidence.EvidenceError) as err:
            evidence.resolve_quote(repeated_cafe, "Cafe\u0301")
        self.assertEqual(err.exception.category, "ambiguous_quote")
        self.assertEqual(
            evidence.resolve_quote(repeated_cafe, "Our Cafe\u0301"),
            "Our Caf\u00e9",
        )

    def test_emoji_utf16_offsets_with_normalized_quotes(self):
        text = "\U0001f600 \U0001f3a8 Build a 3-page website for our caf\u00e9. I\u2019ll provide the logo."
        reviewed = evidence.review(text, [
            ModelFinding(
                id="logo_provider", label="Logo Provider", status="confirmed",
                value="Client", quotes=["I'll provide the logo"], reason="ok",
            ),
            ModelFinding(
                id="page_count", label="Page Count", status="confirmed",
                value="3", quotes=["3-page website for our cafe\u0301"], reason="ok",
            ),
        ], False)
        encoded = text.encode("utf-16-le")
        for item, expected_quote in zip(
            reviewed, ("I\u2019ll provide the logo", "3-page website for our caf\u00e9"), strict=True
        ):
            span = item.evidence[0]
            self.assertEqual(span.quote, expected_quote)
            self.assertEqual(encoded[2 * span.start:2 * span.end].decode("utf-16-le"), expected_quote)
            self.assertGreater(span.start, 4)

    def test_quote_resolution_rejects_fabrications_edits_and_stripping(self):
        simple = FIXTURES["simple"].text
        cases = [
            (simple, "invented quote"),
            (simple, "private-model-output"),
            (simple, "four-page"),
            (simple, "January 21"),
            (simple, "6 pages"),
            (simple, "I will provide the logo"),
            (simple, "I'll provide logo"),
            (simple, "website three-page"),
            (simple, "Cafe"),
            (simple, "cafe"),
            ("Build a 3-page site for my cafe\u0301.", "cafe"),
            (SAMPLE, "Five-page"),
            ("Need 2\u00b2 pages.", "22 pages"),
            ("Need 2 pages.", "2\u00b2 pages"),
            (simple, "Home,  Menu and Contact"),
            (simple, ""),
        ]
        for source, bad_quote in cases:
            with self.subTest(bad_quote=bad_quote), self.assertRaises(evidence.EvidenceError) as err:
                evidence.resolve_quote(source, bad_quote)
            self.assertEqual(err.exception.category, "unsupported_quote")

    def test_general_logo_brief_resolves_normalized_quote_without_website_score(self):
        text = "Design a logo for my caf\u00e9\u2019s bakery."
        req = AnalysisRequest(text=text, mode="auto")
        cand = _candidate("general", [
            _cand_finding("deliverable", "confirmed", "Logo design", ["Design a logo for my cafe\u0301's bakery."]),
            _cand_finding("style", "missing", None, []),
        ])
        result = hybrid.reconcile(req, None, cand)
        self.assertEqual(result.effective_type, "general")
        self.assertIsNone(result.readiness)
        deliverable = next(f for f in result.findings if f.id == "deliverable")
        span = deliverable.evidence[0]
        self.assertEqual(span.quote, text)
        encoded = text.encode("utf-16-le")
        self.assertEqual(encoded[2 * span.start:2 * span.end].decode("utf-16-le"), text)
        output = result.model_dump_json().lower()
        for leak in ("page_count", "page_names", "logo_provider", "first_draft", "approval"):
            self.assertNotIn(leak, output)
