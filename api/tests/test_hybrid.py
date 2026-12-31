"""Offline tests for deterministic website rules, hybrid reconciliation, and evaluation harness."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from app import analysis, hybrid, limits, provider, rules
from app.schemas import AnalysisRequest, AnalysisResponse
from app.scoring import DECISIONS
from tests import evaluate_hybrid
from tests.fixtures import FIXTURES, ROUND_A, ROUND_B, verify_fixture
from tests.test_analysis import SAMPLE


def _cand_finding(key: str, status: str, value: str | None, quotes: list[str], reason: str = "Reviewed") -> dict:
    return {
        "id": key,
        "label": DECISIONS.get(key, key.replace("_", " ").title()),
        "status": status,
        "value": value,
        "quotes": quotes,
        "reason": reason,
    }


def _candidate(detected_type: str, findings: list[dict], counterevidence: list[dict] | None = None) -> hybrid.HybridCandidate:
    return hybrid.HybridCandidate.model_validate({
        "detected_type": detected_type,
        "findings": findings,
        "counterevidence": counterevidence or [],
    })


def _model_candidates_for_fixture(name: str) -> hybrid.HybridCandidate:
    """Build realistic model candidate outputs covering only unresolved/abstained IDs."""
    mapping: dict[str, tuple[str, list[dict]]] = {
        "sample": ("website", [
            _cand_finding("page_names", "missing", None, []),
            _cand_finding("design", "unclear", None, ["modern"]),
            _cand_finding("first_draft", "unclear", None, ["by January 20"]),
            _cand_finding("approval", "missing", None, []),
        ]),
        "simple": ("website", [
            _cand_finding("design", "unclear", None, ["modern"]),
            _cand_finding("first_draft", "unclear", None, ["by January 20"]),
            _cand_finding("approval", "missing", None, []),
        ]),
        "conflict": ("website", [
            _cand_finding("design", "unclear", None, ["reference websites we'll send you"]),
            _cand_finding("approval", "confirmed", "Marketing manager after checks", [
                "marketing manager", "mobile layout and menu links work correctly",
            ]),
        ]),
        "studio_4of6": ("website", [
            _cand_finding("design", "unclear", None, ["clean"]),
            _cand_finding("approval", "missing", None, []),
        ]),
        "clinic_negation_1of6": ("website", [
            _cand_finding("design", "missing", None, []),
            _cand_finding("logo_provider", "unclear", None, ["We won't supply the logo"]),
            _cand_finding("first_draft", "unclear", None, ["We plan to launch on May 2"]),
            _cand_finding("approval", "confirmed", "Dr. Patel after accessibility checks", [
                "Dr. Patel will sign off once accessibility checks pass.",
            ]),
        ]),
        "supersession_5of6": ("website", [
            _cand_finding("design", "confirmed", "Forest green #1B4332 headers on cream with serif headings", [
                "Use forest green #1B4332 headers on cream background with serif headings",
            ]),
            _cand_finding("approval", "unclear", None, ["Our founder will approve it"]),
        ]),
        "partial_0of6": ("website", [
            _cand_finding("page_count", "unclear", None, ["around 4 pages"]),
            _cand_finding("page_names", "unclear", None, ["Home", "Contact"]),
            _cand_finding("design", "unclear", None, ["sleek and modern"]),
            _cand_finding("logo_provider", "unclear", None, ["We already have a logo"]),
            _cand_finding("first_draft", "unclear", None, ["Ready by June 1"]),
            _cand_finding("approval", "missing", None, []),
        ]),
        "logo": ("general", [
            _cand_finding("deliverable", "confirmed", "Logo design", ["Design a logo for my bakery."]),
            _cand_finding("style", "missing", None, []),
        ]),
        "override": ("website", [
            _cand_finding("deliverable", "confirmed", "Website request", ["five-page website"]),
        ]),
        "brochure_general": ("general", [
            _cand_finding("deliverable", "confirmed", "Event brochure copy", ["two-fold event brochure"]),
            _cand_finding("deadline", "unclear", None, ["by April 12"]),
        ]),
    }
    det_type, findings = mapping[name]
    return _candidate(det_type, findings)


class RuleExtractionTests(unittest.TestCase):
    def test_frozen_fixture_rule_states(self):
        for name, spec in FIXTURES.items():
            if spec.rule_states is None:
                continue
            with self.subTest(fixture=name):
                obs = rules.extract_website(spec.text)
                self.assertEqual({k: obs[k].state for k in DECISIONS}, spec.rule_states)
                encoded = spec.text.encode("utf-16-le")
                for item in obs.values():
                    for sp in item.spans:
                        self.assertEqual(spec.text[sp.char_start:sp.char_end], sp.quote)
                        self.assertEqual(
                            encoded[2 * sp.start:2 * sp.end].decode("utf-16-le"),
                            sp.quote,
                        )

    def test_negation_hypothetical_and_supersession_variants(self):
        # Negated logo must NOT verify.
        for text in (
            "Build a 3-page website. We won't supply the logo.",
            "Build a 3-page website. We will not provide the logo.",
            "Build a 3-page website. We don't have a logo yet.",
            "Build a 3-page website. We already have a logo.",
            "Build a 3-page website. We might provide the logo if needed.",
        ):
            with self.subTest(text=text):
                obs = rules.extract_website(text)
                self.assertNotEqual(obs["logo_provider"].state, "verified")

        # Negated or non-website page counts must not cause conflicts.
        obs_neg = rules.extract_website("We want a 4-page website, not a 10-page site. It includes a 2-page PDF brochure.")
        self.assertEqual(obs_neg["page_count"].state, "verified")
        self.assertEqual(obs_neg["page_count"].value, "4")

        # Explicit supersession replaces historical count cleanly.
        for text, expected in (
            ("Instead of 3 pages, make it 5 pages.", "5"),
            ("Changed from 4 pages to 6 pages.", "6"),
            ("Originally 4 pages, now 5 pages.", "5"),
            ("Forget the 4 pages, we need 7 pages.", "7"),
        ):
            with self.subTest(text=text):
                obs = rules.extract_website(text)
                self.assertEqual(obs["page_count"].state, "verified")
                self.assertEqual(obs["page_count"].value, expected)

        # Ranges and competing alternatives are conflicts.
        for text in (
            "Build a 4-5 page website.",
            "We need four or five pages for our website.",
            "Build a five-page website. Or maybe six pages.",
        ):
            with self.subTest(text=text):
                obs = rules.extract_website(text)
                self.assertEqual(obs["page_count"].state, "conflict")
                self.assertIsNone(obs["page_count"].value)

        # Optional extra page scope conflicts count and page_names.
        obs_opt = rules.extract_website(
            "Build a 4-page site: Home, About, Services, Contact. Optionally add a blog page if approved."
        )
        self.assertEqual(obs_opt["page_count"].state, "conflict")
        self.assertEqual(obs_opt["page_names"].state, "conflict")

        # Blueprint conditional non-"page" scope example: "Add a shop if funded."
        obs_shop = rules.extract_website(
            "Build a 4-page website: Home, About, Services, Contact. Add a shop if funded."
        )
        self.assertEqual(obs_shop["page_count"].state, "conflict")
        self.assertEqual(obs_shop["page_names"].state, "conflict")

        # Parenthesized page list.
        obs_paren = rules.extract_website("Build a 4-page website (Home, Services, Pricing, Contact).")
        self.assertEqual(obs_paren["page_count"].state, "verified")
        self.assertEqual(obs_paren["page_count"].value, "4")
        self.assertEqual(obs_paren["page_names"].state, "verified")
        self.assertEqual(obs_paren["page_names"].value, "Home, Services, Pricing, Contact")

        # Launch-only date does NOT verify or pollute first_draft.
        obs_launch = rules.extract_website("Build a 3-page website. We plan to launch on May 2.")
        self.assertEqual(obs_launch["first_draft"].state, "abstain")

        # Explicit first-draft date verifies regardless of scope clarity.
        obs_draft = rules.extract_website("Build maybe 4 or 5 pages. Initial draft by April 15.")
        self.assertEqual(obs_draft["first_draft"].state, "verified")
        self.assertEqual(obs_draft["first_draft"].value, "April 15")

        # Rules never verify design or approval.
        for text in (
            "Use #112233 headers on white. Pat approves after QA.",
            "Make it modern and sleek. Our boss will sign off.",
        ):
            obs = rules.extract_website(text)
            self.assertNotEqual(obs["design"].state, "verified")
            self.assertEqual(obs["approval"].state, "abstain")

        # Logo-only design request must NOT confirm logo_provider.
        obs_logo = rules.extract_website("Design a logo for my bakery.")
        self.assertNotEqual(obs_logo["logo_provider"].state, "verified")

    def test_single_fact_mutations(self):
        base = "Build a 3-page website. Pages: Home, Menu, Contact. I'll provide the logo."
        obs_base = rules.extract_website(base)
        self.assertEqual(obs_base["page_count"].value, "3")
        self.assertEqual(obs_base["page_names"].state, "verified")
        self.assertEqual(obs_base["logo_provider"].value, "Client")

        # Mutate count only -> list becomes partial/conflict, logo stays verified.
        mut_count = base.replace("3-page", "4-page")
        obs_mc = rules.extract_website(mut_count)
        self.assertEqual(obs_mc["page_count"].value, "4")
        self.assertEqual(obs_mc["page_names"].state, "partial")
        self.assertEqual(obs_mc["logo_provider"].value, "Client")

        # Add explicit first draft -> only first_draft changes.
        mut_draft = base + " First draft by March 1."
        obs_md = rules.extract_website(mut_draft)
        self.assertEqual(obs_md["page_count"].value, "3")
        self.assertEqual(obs_md["page_names"].state, "verified")
        self.assertEqual(obs_md["logo_provider"].value, "Client")
        self.assertEqual(obs_md["first_draft"].value, "March 1")

        # Change logo supplier to negated -> only logo_provider changes.
        mut_logo = base.replace("I'll provide the logo.", "We won't supply the logo.")
        obs_ml = rules.extract_website(mut_logo)
        self.assertEqual(obs_ml["page_count"].value, "3")
        self.assertEqual(obs_ml["page_names"].state, "verified")
        self.assertEqual(obs_ml["logo_provider"].state, "partial")

    def test_utf16_offsets_with_emoji_and_curly_apostrophes(self):
        text = "😀 Build a 3-page café website. I’ll provide the logo. First draft by May 5."
        obs = rules.extract_website(text)
        self.assertEqual(obs["page_count"].value, "3")
        self.assertEqual(obs["logo_provider"].value, "Client")
        self.assertEqual(obs["first_draft"].value, "May 5")
        encoded = text.encode("utf-16-le")
        for key in ("page_count", "logo_provider", "first_draft"):
            sp = obs[key].spans[0]
            self.assertEqual(encoded[2 * sp.start:2 * sp.end].decode("utf-16-le"), sp.quote)
            self.assertGreater(sp.start, 1)  # shifted by surrogate pair emoji


class HybridReconciliationTests(unittest.TestCase):
    def test_all_frozen_fixtures_end_to_end(self):
        for name, spec in FIXTURES.items():
            with self.subTest(fixture=name):
                req = AnalysisRequest(text=spec.text, mode=spec.mode)
                obs = rules.extract_website(spec.text) if spec.mode != "general" else None
                cand = _model_candidates_for_fixture(name)
                result = hybrid.reconcile(req, obs, cand)
                verify_fixture(name, result)
                # Ensure public schema validates cleanly.
                AnalysisResponse.model_validate(result.model_dump())

    def test_unsupported_model_override_cannot_erase_verified_fact(self):
        req = AnalysisRequest(text=SAMPLE, mode="auto")
        obs = rules.extract_website(SAMPLE)
        # Model falsely claims page_count is missing AND tries to override logo with non-contrary quote.
        cand = _candidate("website", [
            _cand_finding("page_count", "missing", None, [], "Missed count"),
            _cand_finding("logo_provider", "unclear", None, ["I'll provide the logo"], "Doubtful"),
            _cand_finding("page_names", "missing", None, []),
            _cand_finding("design", "unclear", None, ["modern"]),
            _cand_finding("first_draft", "unclear", None, ["by January 20"]),
            _cand_finding("approval", "missing", None, []),
        ], counterevidence=[
            {"id": "page_count", "quotes": ["modern"], "reason": "Unrelated quote"},
        ])
        result = hybrid.reconcile(req, obs, cand)
        verify_fixture("sample", result)

    def test_real_counterevidence_reopens_verified_decision(self):
        # Craft a subtle contradiction missed by initial count rule? Simulate via logo nuance.
        text = "Make a 3-page website. We will provide the logo. Actually, never mind—we can't deliver the logo file."
        req = AnalysisRequest(text=text, mode="website")
        obs = rules.extract_website(text)
        # Force a verified observation to verify reconciliation reopens on real contrary literal quote.
        verified_obs = dict(obs)
        sp = obs["logo_provider"].spans[0] if obs["logo_provider"].spans else rules.RuleSpan("We will provide the logo", 23, 47, 23, 47)
        verified_obs["logo_provider"] = rules.RuleObservation("logo_provider", "verified", "Client", (sp,), "Explicit supply.")
        cand = _candidate("website", [
            _cand_finding("page_names", "missing", None, []),
            _cand_finding("design", "missing", None, []),
            _cand_finding("first_draft", "missing", None, []),
            _cand_finding("approval", "missing", None, []),
        ], counterevidence=[
            {"id": "logo_provider", "quotes": ["we can't deliver the logo file"], "reason": "Later retracted."},
        ])
        result = hybrid.reconcile(req, verified_obs, cand)
        by_id = {f.id: f for f in result.findings}
        self.assertEqual(by_id["logo_provider"].status, "unclear")
        self.assertIsNone(by_id["logo_provider"].value)
        quotes = [e.quote for e in by_id["logo_provider"].evidence]
        self.assertIn("we can't deliver the logo file", quotes)
        self.assertEqual(result.readiness.confirmed, 1)  # only page_count remains confirmed

    def test_superseded_historical_quote_cannot_reopen_verified_count(self):
        text = "Instead of 3 pages, make it 4 pages: Home, Pricing, FAQ, Contact. We will supply the logo."
        req = AnalysisRequest(text=text, mode="website")
        obs = rules.extract_website(text)
        self.assertEqual(obs["page_count"].value, "4")
        cand = _candidate("website", [
            _cand_finding("design", "missing", None, []),
            _cand_finding("first_draft", "missing", None, []),
            _cand_finding("approval", "missing", None, []),
        ], counterevidence=[
            {"id": "page_count", "quotes": ["3 pages"], "reason": "Historical superseded count."},
        ])
        result = hybrid.reconcile(req, obs, cand)
        by_id = {f.id: f for f in result.findings}
        self.assertEqual(by_id["page_count"].status, "confirmed")
        self.assertEqual(by_id["page_count"].value, "4")

    def test_partial_rule_survives_model_missing_claim(self):
        req = AnalysisRequest(text=SAMPLE, mode="auto")
        obs = rules.extract_website(SAMPLE)
        # Rule found partial 'modern' and 'by January 20'; model falsely says 'missing'.
        cand = _candidate("website", [
            _cand_finding("page_names", "missing", None, []),
            _cand_finding("design", "missing", None, []),
            _cand_finding("first_draft", "missing", None, []),
            _cand_finding("approval", "missing", None, []),
        ])
        result = hybrid.reconcile(req, obs, cand)
        by_id = {f.id: f for f in result.findings}
        self.assertEqual(by_id["design"].status, "unclear")
        self.assertEqual(by_id["first_draft"].status, "unclear")
        self.assertEqual(by_id["first_draft"].evidence[0].quote, "by January 20")

    def test_omitted_requested_id_and_fabricated_quotes_fail_closed(self):
        req = AnalysisRequest(text=SAMPLE, mode="auto")
        obs = rules.extract_website(SAMPLE)
        # Omit approval.
        with self.assertRaisesRegex(ValueError, "Missing required review"):
            hybrid.reconcile(req, obs, _candidate("website", [
                _cand_finding("page_names", "missing", None, []),
                _cand_finding("design", "unclear", None, ["modern"]),
                _cand_finding("first_draft", "unclear", None, ["by January 20"]),
            ]))
        # Fabricated quote.
        with self.assertRaisesRegex(ValueError, "exact substrings"):
            hybrid.reconcile(req, obs, _candidate("website", [
                _cand_finding("page_names", "missing", None, []),
                _cand_finding("design", "unclear", None, ["invented style"]),
                _cand_finding("first_draft", "unclear", None, ["by January 20"]),
                _cand_finding("approval", "missing", None, []),
            ]))
        # Duplicate JSON key rejected.
        raw = '{"detected_type":"website","detected_type":"general","findings":[],"counterevidence":[]}'
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            hybrid.parse_candidate(raw)
        # Launch-only date rejected even if model proposes confirmed.
        launch_text = "Build a 3-page website. We plan to launch on May 2."
        with self.assertRaisesRegex(ValueError, "first draft"):
            hybrid.reconcile(
                AnalysisRequest(text=launch_text, mode="website"),
                rules.extract_website(launch_text),
                _candidate("website", [
                    _cand_finding("page_names", "missing", None, []),
                    _cand_finding("design", "missing", None, []),
                    _cand_finding("logo_provider", "missing", None, []),
                    _cand_finding("first_draft", "confirmed", "May 2", ["We plan to launch on May 2"]),
                    _cand_finding("approval", "missing", None, []),
                ]),
            )
        # Approver without criteria rejected.
        appr_text = "Build a 3-page website. Our founder will approve it."
        with self.assertRaisesRegex(ValueError, "Approval"):
            hybrid.reconcile(
                AnalysisRequest(text=appr_text, mode="website"),
                rules.extract_website(appr_text),
                _candidate("website", [
                    _cand_finding("page_names", "missing", None, []),
                    _cand_finding("design", "missing", None, []),
                    _cand_finding("logo_provider", "missing", None, []),
                    _cand_finding("first_draft", "missing", None, []),
                    _cand_finding("approval", "confirmed", "Founder", ["Our founder will approve it"]),
                ]),
            )

    def test_auto_general_discards_website_rules_and_prompts_omit_raw_text(self):
        text = "Design a 2-page brochure for my bakery."
        req = AnalysisRequest(text=text, mode="auto")
        obs = rules.extract_website(text)
        # Prompt must never include client text.
        prompt = hybrid.build_instructions("auto", obs)
        self.assertNotIn("bakery", prompt)
        self.assertNotIn("brochure", prompt)
        # Even if rules found a count match, auto->general discards it and leaves readiness null.
        cand = _candidate("general", [
            _cand_finding("deliverable", "confirmed", "Brochure", ["2-page brochure"]),
        ])
        result = hybrid.reconcile(req, obs, cand)
        self.assertEqual(result.effective_type, "general")
        self.assertIsNone(result.readiness)
        self.assertNotIn("Launch date", result.draft.brief)

    def test_schema_strictness_for_both_providers(self):
        for name, schema in (("groq", hybrid.hybrid_schema()), ("gemini", hybrid.gemini_hybrid_schema())):
            with self.subTest(provider=name):
                self.assertFalse(schema["additionalProperties"])
                self.assertEqual(set(schema["required"]), {"detected_type", "findings", "counterevidence"})
        self.assertNotIn("$defs", hybrid.gemini_hybrid_schema())

    def test_round_lists_match_blueprint_budget(self):
        self.assertEqual(ROUND_A, ("sample", "simple", "conflict", "logo"))
        self.assertEqual(len(ROUND_B), 6)
        self.assertLessEqual(len(ROUND_A) + len(ROUND_B), 10)


class HybridPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_mocked_run_preserves_sample_and_general_contracts(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = 10000
            db = limits.Ledger(Path(tmp) / "h.db", clock=lambda: now)
            with (
                patch.object(limits, "ledger", db),
                patch.dict(os.environ, BR_PRIMARY_PROVIDER="groq", GROQ_API_KEY="mock-key", BR_GEMINI_VERIFIED="0"),
                patch("httpx.AsyncClient.post") as post,
            ):
                for name in ("sample", "simple", "conflict", "logo"):
                    spec = FIXTURES[name]
                    now += 301
                    cand_json = _model_candidates_for_fixture(name).model_dump_json()
                    post.return_value = httpx.Response(200, json={
                        "usage": {"total_tokens": 350},
                        "choices": [{"finish_reason": "stop", "message": {"content": cand_json}}],
                    })
                    result = await analysis.run(AnalysisRequest(text=spec.text, mode=spec.mode))
                    verify_fixture(name, result)
                self.assertEqual(post.await_count, 4)

    async def test_provider_schema_rejects_extra_keys(self):
        with self.assertRaises(ValidationError):
            hybrid.parse_candidate('{"detected_type":"website","findings":[],"counterevidence":[],"extra":1}')

    async def test_evaluate_hybrid_run_case_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = 20000
            db = limits.Ledger(Path(tmp) / "eval.db", clock=lambda: now)
            cand_json = _model_candidates_for_fixture("sample").model_dump_json()
            with (
                patch.object(limits, "ledger", db),
                patch.dict(os.environ, GROQ_API_KEY="mock-key", BR_GEMINI_VERIFIED="0"),
                patch("httpx.AsyncClient.post") as post,
            ):
                post.return_value = httpx.Response(200, json={
                    "usage": {"total_tokens": 320},
                    "choices": [{"finish_reason": "stop", "message": {"content": cand_json}}],
                })
                ok = await evaluate_hybrid.run_case("sample", "hybrid-evaluation")
                self.assertTrue(ok)
                self.assertEqual(post.await_count, 1)


if __name__ == "__main__":
    unittest.main()
