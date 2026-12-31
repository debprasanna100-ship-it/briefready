"""Offline reconciliation of explicit nulls in otherwise valid candidate JSON."""
import unittest

from pydantic import ValidationError

from app import evidence, hybrid, rules
from app.schemas import AnalysisRequest
from tests.fixtures import FIXTURES, verify_fixture
from tests.test_hybrid import _cand_finding, _candidate, _model_candidates_for_fixture


class NullRecovery(unittest.TestCase):
    def setUp(self):
        self.logs = self.enterContext(self.assertLogs("briefready", level="WARNING"))

    def reconcile(self, text, key, quotes, *, counter=None):
        obs = rules.extract_website(text)
        items = [_cand_finding(k, "missing", None, []) for k in hybrid.requested_ids(obs) if k != key]
        items.append(_cand_finding(key, "confirmed", None, quotes, "untrusted reason"))
        candidate = _candidate("website", items, counter)
        result = hybrid.reconcile(AnalysisRequest(text=text), obs, candidate)
        finding = next(f for f in result.findings if f.id == key)
        self.assertNotIn("untrusted reason", finding.reason)
        self.assertTrue(finding.evidence)
        encoded = text.encode("utf-16-le")
        for span in finding.evidence:
            self.assertEqual(encoded[2*span.start:2*span.end].decode("utf-16-le"), span.quote)
        self.assertEqual(sum(key in q.finding_ids for q in result.questions),
                         int(finding.status == "unclear"))
        return finding

    def test_conflicting_cafe_split_and_contiguous_approval(self):
        text = FIXTURES["conflict"].text
        for split in (True, False):
            candidate = _model_candidates_for_fixture("conflict")
            for item in candidate.findings:
                item.status, item.value = "confirmed", None
                if item.id == "approval" and not split:
                    item.quotes = [text[text.index("our marketing manager"):]]
            result = hybrid.reconcile(AnalysisRequest(text=text), None, candidate)
            verify_fixture("conflict", result)
            by_id = {f.id: f for f in result.findings}
            self.assertIn(by_id["approval"].value, text)
            self.assertIn("marketing manager", by_id["approval"].value)
            self.assertIn("mobile layout and menu links work correctly", by_id["approval"].value)
            self.assertEqual(result.readiness.confirmed, 3)
            self.assertEqual({q.finding_ids[0] for q in result.questions},
                             {"page_count", "page_names", "design"})
        logged = str(self.logs.output)
        for key in ("design", "approval"):
            self.assertIn("category=confirmed_without_value decision=" + key, logged)
        self.assertNotIn("marketing manager", logged)

    def test_verified_values_use_rules_for_each_objective_decision(self):
        for name, key in [("sample", "page_count"), ("simple", "page_names"),
                          ("sample", "logo_provider"), ("studio_4of6", "first_draft")]:
            with self.subTest(key=key):
                spec = FIXTURES[name]
                obs = rules.extract_website(spec.text)
                cand = _model_candidates_for_fixture(name)
                cand.findings.append(hybrid.CandidateFinding.model_validate(
                    _cand_finding(key, "confirmed", None, [s.quote for s in obs[key].spans])))
                result = hybrid.reconcile(AnalysisRequest(text=spec.text), obs, cand)
                verify_fixture(name, result)
                self.assertEqual(next(f.value for f in result.findings if f.id == key), obs[key].value)

    def test_other_explicit_approval_and_visual_directive(self):
        clause = "Our editor will sign off once accessibility checks pass"
        finding = self.reconcile("🌿 A journal website. " + clause + ".", "approval",
                                 ["editor", "accessibility checks pass"])
        self.assertEqual(finding.status, "confirmed")
        self.assertEqual(finding.value.rstrip("."), clause)
        directive = "Use #123ABC for buttons"
        self.assertEqual(self.reconcile(directive + ".", "design", [directive]).value, directive)

    def test_partial_or_conflicting_evidence_stays_unresolved(self):
        for key, text, quotes in [
            ("page_count", FIXTURES["conflict"].text, ["five-page", "six pages"]),
            ("page_names", FIXTURES["conflict"].text, ["Home", "Menu", "Contact"]),
            ("page_count", "We might need 8 pages.", ["8 pages"]),
            ("first_draft", "Website due by July 18.", ["by July 18"]),
            ("first_draft", "First draft by April 7. First draft by April 9.", ["First draft by April 7"]),
            ("logo_provider", "We won't supply the logo.", ["supply the logo"]),
            ("design", "Make it modern.", ["modern"]),
            ("design", "Use #123ABC for buttons. Make the buttons red.", ["Use #123ABC for buttons"]),
            ("approval", "Our founder will approve it.", ["Our founder will approve it"]),
            ("approval", "The approver is our director.", ["our director"]),
            ("approval", "Our editor will approve it once the links work.", ["editor"]),
            ("approval", "Our editor might approve it once tests pass.", ["editor", "tests pass"]),
            ("approval", "Our editor will approve it once tests pass. Our lead will approve when links work.",
             ["editor", "tests pass"]),
            ("approval", "Our editor will approve it once the website looks good.", ["editor", "looks good"]),
        ]:
            with self.subTest(key=key, text=text):
                finding = self.reconcile(text, key, quotes)
                self.assertEqual(finding.status, "unclear")
                self.assertIsNone(finding.value)

    def test_counterevidence_prevents_confirmation(self):
        text = "First draft by April 7. Actually the preview might slip."
        finding = self.reconcile(text, "first_draft", ["First draft by April 7"], counter=[{
            "id": "first_draft", "quotes": ["the preview might slip"], "reason": "untrusted reason",
        }])
        self.assertEqual(finding.status, "unclear")
        self.assertIsNone(finding.value)

    def test_fabricated_irrelevant_and_missing_quotes_fail_closed(self):
        for key, quotes in [("approval", ["invented"]), ("approval", ["five-page"]),
                            ("approval", ["first draft"]), ("page_count", ["marketing manager"]),
                            ("design", ["designer"]), ("logo_provider", [])]:
            with self.subTest(key=key, quotes=quotes), self.assertRaises((hybrid.ReviewError, evidence.EvidenceError)):
                self.reconcile(FIXTURES["conflict"].text, key, quotes)

    def test_no_recovery_for_general_unknown_ids_or_omitted_fields(self):
        item = _cand_finding("private-identifier", "confirmed", None, ["logo"])
        for mode in ("general", "website"):
            with self.assertRaises(hybrid.ReviewError):
                hybrid.reconcile(AnalysisRequest(text="A logo", mode=mode), None, _candidate(mode, [item]))
        self.assertNotIn("private-identifier", str(self.logs.output))
        self.assertIn("decision=other", str(self.logs.output))
        del item["value"]
        with self.assertRaises(ValidationError):
            _candidate("website", [item])
