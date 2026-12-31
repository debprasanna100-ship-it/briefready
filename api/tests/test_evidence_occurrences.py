"""Offline source highlighting checks, independent of model transport."""
import unittest

from app import evidence, hybrid, rules
from app.schemas import AnalysisRequest, Evidence, ModelFinding
from tests.fixtures import HOLDOUT, verify_fixture
from tests.test_hybrid import _candidate, _cand_finding


def analyze(text, design=None):
    observations = rules.extract_website(text)
    candidate = _candidate("website", [
        _cand_finding(key, "confirmed", design, [design]) if key == "design" and design
        else _cand_finding(key, "missing", None, [])
        for key in hybrid.requested_ids(observations)
    ])
    return hybrid.reconcile(AnalysisRequest(text=text), observations, candidate)


def spans(result, key):
    return next(f.evidence for f in result.findings if f.id == key)


def intervals(result, key):
    return sorted((s.start, s.end, s.quote) for s in spans(result, key))


class EvidenceOccurrences(unittest.TestCase):
    def test_orchard_exact_offsets_and_fixture_rejects_false_positive(self):
        spec = HOLDOUT["orchard"]
        result = analyze(spec.text, "Use #223344 for headings")
        verify_fixture("orchard", result)
        self.assertEqual(intervals(result, "design"), [(50, 74, "Use #223344 for headings")])
        for key in ("page_count", "page_names"):
            bad = result.model_copy(deep=True)
            spans(bad, key).append(Evidence(quote="4", start=59, end=60))
            with self.assertRaisesRegex(AssertionError, "overlaps the color"):
                verify_fixture("orchard", bad)

    def test_range_after_emoji_ignores_dates_prices_and_colors(self):
        for phrase, left, right in (("8-9 pages", "8", "9 pages"), ("8 to 9 pages", "8", "9 pages"),
                                    ("eight or nine pages", "eight", "nine pages")):
            prefix = "🪴 Budget $8. On May 8, use #888888. We need "
            text = prefix + phrase + ". Review 8/9. Order 18 costs €8. We have eight staff."
            result = analyze(text, "#888888")
            start = len(prefix.encode("utf-16-le")) // 2
            end = start + len(phrase)
            expected = [(start, start + len(left), left), (start, end, phrase),
                        (end - len(right), end, right)]
            for key in ("page_count", "page_names"):
                self.assertEqual(intervals(result, key), expected)
            color = prefix.index("#") + 1
            self.assertEqual(intervals(result, "design"), [(color, color + 7, "#888888")])

    def test_repeated_counts_preserve_only_relevant_mentions(self):
        text = "A 4-page PDF. Build a 4-page site. Budget $4. Keep 4 pages. Again a 4-page site."
        result = analyze(text)
        self.assertEqual(result.readiness.confirmed, 1)
        self.assertEqual(intervals(result, "page_count"), [
            (pos, pos + len(label), label) for pos, label in [
                (text.index("4-page site"), "4-page"), (text.index("4 pages"), "4 pages"),
                (text.rindex("4-page site"), "4-page"),
            ]
        ])

    def test_repeated_range_and_page_name_boundaries(self):
        text = "A 3-6 pages website. Budget $3. Again 3-6 pages. Review May 3."
        result = analyze(text)
        for key in ("page_count", "page_names"):
            self.assertEqual([s.start for s in spans(result, key) if s.quote == "3"],
                             [text.index("3-6"), text.rindex("3-6")])
        text = "A 2-page site: Home and Contact. Contact me at Home after lunch."
        result = analyze(text)
        self.assertEqual([s.start for s in spans(result, "page_names")],
                         [text.index("Home"), text.index("Contact")])

    def test_bare_page_number_requires_context_and_whole_token(self):
        item = ModelFinding(id="page_count", label="Scope", status="unclear", value=None,
                            quotes=["4"], reason="Unresolved scope")
        for text in ("Budget $4. Review May 4. Use #444444.", "A 14-page site.", "Code A4."):
            with self.assertRaises(evidence.EvidenceError):
                evidence.review(text, [item], True)
        text = "May 4. Budget $4. We need 4 pages. Repeat 4 pages."
        reviewed = evidence.review(text, [item], True)[0]
        self.assertEqual([s.start for s in reviewed.evidence],
                         [text.index("4 pages"), text.rindex("4 pages")])
        item.quotes = ["4 pages"]
        with self.assertRaises(evidence.EvidenceError):
            evidence.review("We need 14 pages.", [item], True)
        item.quotes = ["fabricated"]
        with self.assertRaisesRegex(evidence.EvidenceError, "exact substrings"):
            evidence.review(text, [item], True)
