import unittest

from app.analysis import assemble
from app.evidence import review
from app.schemas import AnalysisRequest, ModelAnalysis, ModelFinding, Question
from app.scoring import DECISIONS, readiness


SAMPLE = "Make a modern five-page website by January 20. I'll provide the logo."


def website():
    findings = []
    questions = []
    for key, value, quote in [
        ("page_count", "5", "five-page"),
        ("page_names", None, None),
        ("design", None, "modern"),
        ("logo_provider", "Client", "I'll provide the logo"),
        ("first_draft", None, "by January 20"),
        ("approval", None, None),
    ]:
        status = "confirmed" if value else ("unclear" if quote else "missing")
        findings.append(ModelFinding(
            id=key, label=DECISIONS[key], reason="Example", status=status,
            value=value, quotes=[quote] if quote else [],
        ))
        if not value:
            questions.append(Question(
                text=f"Please clarify {DECISIONS[key]}?", finding_ids=[key],
                priority="high" if key == "approval" else "medium",
            ))
    return ModelAnalysis(detected_type="website", findings=findings, questions=questions)


class AnalysisTests(unittest.TestCase):
    def test_single_approval_quote_requires_real_actor_and_condition(self):
        def with_approval(source, quote):
            data = website()
            item = data.findings[-1]
            item.status, item.value, item.quotes = "confirmed", "Approval", [quote]
            data.questions = [q for q in data.questions if "approval" not in q.finding_ids]
            return assemble(AnalysisRequest(text=SAMPLE + " " + source), data)

        for clause in ("Our project lead will approve it once the checkout tests pass.",
                       "Pat approves after QA.", "The editor signs off when every link works."):
            result = with_approval(clause, clause)
            self.assertEqual(result.readiness.confirmed, 3)
            self.assertEqual(result.findings[-1].evidence[0].quote, clause)
        for clause in ("Pat approves.", "The menu works.", "Pat approves when ready.",
                       "Someone approves after QA.", "Pat might approve after QA.",
                       "Pat will not approve after QA.", "The owner approves when it looks good."):
            with self.assertRaises(ValueError):
                with_approval(clause, clause)
        with self.assertRaises(ValueError):
            with_approval("Pat approves.", "Pat approves after QA.")

    def test_five_page_sample(self):
        result = assemble(AnalysisRequest(text=SAMPLE), website())
        self.assertEqual(result.readiness.confirmed, 2)
        self.assertEqual(result.readiness.percent, 33.3)
        self.assertEqual(result.questions[0].priority, "high")
        self.assertEqual(len(result.draft.checklist), 6)
        self.assertTrue(all(not item.checked for item in result.draft.checklist))
        self.assertIn("First-draft milestone: To be confirmed", result.draft.brief)
        self.assertIn("Launch date: To be confirmed", result.draft.brief)
        for finding in result.findings:
            self.assertEqual(bool(finding.evidence), finding.status != "missing")
            for span in finding.evidence:
                self.assertEqual(SAMPLE[span.start:span.end], span.quote)

    def test_score_order_and_extra_findings(self):
        findings = website().findings
        extra = findings[0].model_copy(update={"id": "budget"})
        for n, expected in enumerate([0, 16.7, 33.3, 50, 66.7, 83.3, 100]):
            for i, f in enumerate(findings):
                f.status = "confirmed" if i < n else "unclear"
            self.assertEqual(readiness(findings).percent, expected)
            self.assertEqual(readiness([extra, *reversed(findings)]).percent, expected)

    def test_reject_bad_ids_and_questions(self):
        for change in (
            lambda d: d.findings.pop(0),
            lambda d: d.findings.append(d.findings[0]),
            lambda d: d.questions.pop(),
            lambda d: d.questions[0].finding_ids.append("invented"),
            lambda d: d.findings[1].quotes.append("website"),
            lambda d: d.findings[0].quotes.clear(),
            lambda d: d.findings[0].quotes.append("Five-page"),
        ):
            data = website()
            change(data)
            with self.assertRaises(ValueError):
                assemble(AnalysisRequest(text=SAMPLE), data)

    def test_partial_decisions_and_contradictions(self):
        with self.assertRaises(ValueError):
            assemble(AnalysisRequest(text=SAMPLE + " We need 7 pages."), website())
        for index in (1, 5):
            data = website()
            f = data.findings[index]
            f.status, f.value, f.quotes = "confirmed", "Pat", ["Pat"]
            data.questions = [q for q in data.questions if f.id not in q.finding_ids]
            with self.assertRaises(ValueError):
                assemble(AnalysisRequest(text=SAMPLE + " Pat"), data)

    def test_conflict_needs_separate_counts(self):
        req = AnalysisRequest(text=SAMPLE + " Or maybe seven pages.")
        data = website()
        count, names = data.findings[:2]
        count.status, count.value, count.quotes = "unclear", None, [req.text]
        names.status, names.quotes = "unclear", ["seven pages"]
        data.questions[0].finding_ids.append("page_count")
        with self.assertRaisesRegex(ValueError, "both counts separately"):
            assemble(req, data)
        count.quotes = ["five-page", "seven pages"]
        self.assertEqual(assemble(req, data).readiness.confirmed, 1)

    def test_utf16_repeated_and_overlapping(self):
        f = website().findings[0]
        f.quotes = ["aba", "bab"]
        spans = review("😀ababa", [f], False)[0].evidence
        self.assertEqual([(s.start, s.end) for s in spans], [(2, 5), (3, 6), (4, 7)])

    def test_vague_style_and_unassigned_date_cannot_be_confirmed(self):
        for index in (2, 4):
            data = website()
            f = data.findings[index]
            f.status, f.value = "confirmed", f.quotes[0]
            data.questions = [q for q in data.questions if f.id not in q.finding_ids]
            with self.assertRaises(ValueError):
                assemble(AnalysisRequest(text=SAMPLE), data)

    def test_complete_website(self):
        text = SAMPLE + " Home About Work News Contact. Navy text on white. First draft by January 20. Pat approves after QA."
        data = website()
        for index, quotes in [
            (1, ["Home", "About", "Work", "News", "Contact"]),
            (2, ["Navy text on white"]),
            (4, ["First draft by January 20"]),
            (5, ["Pat approves", "after QA"]),
        ]:
            f = data.findings[index]
            f.status, f.value, f.quotes = "confirmed", ", ".join(quotes), quotes
        data.questions = []
        self.assertEqual(assemble(AnalysisRequest(text=text), data).readiness.percent, 100)

    def test_general_override(self):
        data = website()
        data.findings = [data.findings[3]]
        data.questions = []
        result = assemble(AnalysisRequest(text=SAMPLE, mode="general"), data)
        self.assertIsNone(result.readiness)
        self.assertNotIn("Launch date", result.draft.brief)
