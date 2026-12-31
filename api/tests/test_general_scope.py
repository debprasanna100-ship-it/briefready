import json
import os
import unittest
from unittest.mock import patch

from app import hybrid, provider, rules
from app.schemas import AnalysisRequest
from tests.fixtures import LOGO_GENERAL, verify_fixture
from tests.test_hybrid import _cand_finding, _candidate, _model_candidates_for_fixture


def missing(key):
    return _cand_finding(key, "missing", None, [])


def leaked():
    return [missing(key) for key in ("page_count", "page_names", "logo_provider", "first_draft", "approval")]


def review(text, items, mode="auto", detected="general"):
    return hybrid.reconcile(AnalysisRequest(text=text, mode=mode), rules.extract_website(text),
                            _candidate(detected, items))


class GeneralScope(unittest.TestCase):
    def setUp(self):
        self.logo = _cand_finding("deliverable", "confirmed", "Bakery logo", [LOGO_GENERAL])

    def test_live_leak_shape_is_removed_before_draft_and_questions(self):
        for mode in ("auto", "general"):
            with self.subTest(mode=mode):
                result = review(LOGO_GENERAL, [self.logo, *leaked()], mode)
                verify_fixture("logo", result)
                self.assertIsNone(result.readiness)
                self.assertEqual(len(result.findings), 6)
                self.assertEqual(len(result.draft.checklist), 6)

    def test_fixture_rejects_leaked_or_generic_questions_and_wrong_deliverable(self):
        result = review(LOGO_GENERAL, [self.logo])
        for text in ("Please clarify page count?", "Which website name should we use?", "Please clarify name?"):
            bad = result.model_copy(deep=True)
            bad.questions[0].text = text
            with self.assertRaises(AssertionError):
                verify_fixture("logo", bad)
        result.findings[0].value = "Poster"
        with self.assertRaises(AssertionError):
            verify_fixture("logo", result)

    def test_validate_evidence_even_for_out_of_scope_fields(self):
        with self.assertRaisesRegex(ValueError, "exact substrings"):
            review(LOGO_GENERAL, [self.logo, _cand_finding("page_count", "confirmed", "5", ["five pages"])])
        with self.assertRaises(ValueError):
            review(LOGO_GENERAL, leaked())
        with self.assertRaises(ValueError):
            review(LOGO_GENERAL, [_cand_finding("deliverable", "confirmed", "Website", ["bakery"])])
        with self.assertRaises(hybrid.ReviewError):
            review(LOGO_GENERAL, [self.logo], detected="website")

    def test_detailed_logo_does_not_repeat_answered_questions(self):
        text = "Create a new logo for my studio. Supply SVG files by March 1."
        result = review(text, [
            _cand_finding("deliverable", "confirmed", "Studio logo", ["Create a new logo"]),
            _cand_finding("format", "confirmed", "SVG", ["SVG files"]),
            _cand_finding("deadline", "confirmed", "March 1", ["by March 1"]),
            missing("file_formats"), missing("visual_style"), missing("style"), *leaked(),
        ])
        self.assertEqual([q.finding_ids for q in result.questions], [["style"]])
        self.assertIn("SVG", result.draft.brief)
        self.assertIn("March 1", result.draft.brief)
        self.assertIsNone(result.readiness)

    def test_general_brochure_keeps_real_page_count_without_site_checklist(self):
        text = "Write a 4-page brochure for the museum."
        result = review(text, [
            _cand_finding("deliverable", "confirmed", "Brochure", ["brochure"]),
            _cand_finding("page_count", "confirmed", "4", ["4-page"]),
            missing("page_names"), missing("logo_provider"), missing("target_audience"),
        ])
        self.assertEqual([f.id for f in result.findings], ["deliverable", "page_count", "target_audience"])
        self.assertEqual([q.finding_ids for q in result.questions], [["target_audience"]])
        self.assertIsNone(result.readiness)

    def test_nonvisual_brief_rejects_template_aliases_and_unrelated_real_quotes(self):
        text = "Record a podcast trailer."
        result = review(text, [
            _cand_finding("deliverable", "confirmed", "Podcast trailer", ["podcast trailer"]),
            _cand_finding("first_draft", "unclear", None, ["trailer"]),
            missing("pageCount"), missing("logoSupplier"), missing("design"), missing("duration"),
        ], mode="general")
        self.assertEqual([f.id for f in result.findings], ["deliverable", "duration"])
        self.assertEqual([q.finding_ids for q in result.questions], [["duration"]])
        self.assertIsNone(result.readiness)

    def test_general_only_payloads_omit_website_id_catalog(self):
        with patch.dict(os.environ, BR_LOCAL_DEV="1", BR_XKIRO_ENABLED="1", XKIRO_API_KEY="mock",
                        XKIRO_MODEL=provider.XKIRO_MODEL):
            for request in (AnalysisRequest(text=LOGO_GENERAL),
                            AnalysisRequest(text="Write a radio script.", mode="general")):
                for backend in ("groq", "gemini", "xkiro"):
                    body = json.dumps(provider.prepare(backend, request).payload)
                    for token in ("page_count", "page_names", "logo_provider", "first_draft"):
                        self.assertNotIn(token, body)
                    self.assertIn("counterevidence=[]", body)
                    self.assertIn("general", body)
        website = AnalysisRequest(text="Design a logo and build a website.")
        self.assertIn("page_count", json.dumps(provider.prepare("groq", website).payload))
        self.assertIsNone(hybrid.reconcile(AnalysisRequest(text=LOGO_GENERAL), None,
                                         _model_candidates_for_fixture("logo")).readiness)
