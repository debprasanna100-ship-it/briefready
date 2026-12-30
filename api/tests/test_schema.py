import json
import unittest

from pydantic import ValidationError
from app import analysis, provider, website
from app.schemas import AnalysisRequest
from tests.checkpoint import verify
from tests.evaluate_schema import check_questions
from tests.test_analysis import SAMPLE, website as sample_data
from tests.test_reliability import success


def fields():
    return {f.id: f.model_dump(exclude={"id", "label"}) for f in sample_data().findings}


class SchemaTests(unittest.TestCase):
    def test_fixed_contract_on_both_adapters(self):
        req = AnalysisRequest(text=SAMPLE, mode="website")
        for name in ("groq", "gemini"):
            call = provider.prepare(name, req, fixed_website=True)
            schema = (call.payload["response_format"]["json_schema"]["schema"] if name == "groq"
                      else call.payload["generationConfig"]["responseJsonSchema"])
            self.assertEqual(set(schema["required"]), set(website.DECISIONS))
            self.assertFalse(schema["additionalProperties"])
            candidate = provider.decode(call, success(name == "gemini", content=json.dumps(fields())))
            result = analysis.assemble(req, candidate)
            verify("sample", result)
            check_questions(result)
            self.assertEqual(result.model_dump().keys(), analysis.assemble(req, sample_data()).model_dump().keys())

    def test_inconsistent_or_incomplete_data_fails(self):
        for change in (lambda d: d.pop("design"), lambda d: d.update(unknown=d["design"]),
                       lambda d: d["approval"].update(value="unknown"),
                       lambda d: d["page_count"].update(value=None)):
            data = fields()
            change(data)
            with self.assertRaises(ValidationError):
                website.WebsiteDecisions.model_validate(data)

    def test_evidence_checked_before_questions(self):
        data = fields()
        data["design"]["quotes"] = ["made up"]
        with self.assertRaisesRegex(ValueError, "exact substrings"):
            website.adapt(SAMPLE, website.WebsiteDecisions.model_validate(data))

    def test_repeated_field_is_not_overwritten(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            website.parse('{"design":null,' + json.dumps(fields())[1:])

    def test_questions_follow_only_unresolved_decisions_in_stable_order(self):
        data = dict(reversed(list(fields().items())))
        adapted = website.adapt(SAMPLE, website.WebsiteDecisions.model_validate(data))
        self.assertEqual([q.finding_ids for q in adapted.questions],
                         [["page_names"], ["first_draft"], ["approval"], ["design"]])
        self.assertEqual([q.priority for q in adapted.questions], ["high", "high", "high", "medium"])
        self.assertTrue(all(q.text.endswith("?") for q in adapted.questions))

    def test_completed_decisions_need_no_questions(self):
        data = fields()
        extra = " Home News About Contact Menu. Red text. First draft on Monday. Pat approves after QA."
        for key, quotes in {
            "page_names": ["Home", "News", "About", "Contact", "Menu"],
            "design": ["Red text"], "first_draft": ["First draft on Monday"],
            "approval": ["Pat approves after QA"],
        }.items():
            data[key].update(status="confirmed", value=" ".join(quotes), quotes=quotes)
        model = website.adapt(SAMPLE + extra, website.WebsiteDecisions.model_validate(data))
        self.assertEqual(model.questions, [])

    def test_general_not_forced_to_website(self):
        req = AnalysisRequest(text="Design a logo", mode="general")
        self.assertIsNone(provider.prepare("groq", req).website_source)
        with self.assertRaises(ValueError):
            provider.prepare("groq", req, fixed_website=True)
