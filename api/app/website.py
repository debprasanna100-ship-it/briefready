"""Opt-in evaluation of fixed website decisions. No provider routing here."""
import json
from typing import Literal

from .evidence import check_website, review
from .schemas import Contract, ModelAnalysis, ModelFinding, NonBlank, Question
from .scoring import DECISIONS


class Confirmed(Contract):
    status: Literal["confirmed"]
    value: NonBlank
    quotes: list[NonBlank]
    reason: NonBlank


class Unresolved(Contract):
    status: Literal["unclear", "missing"]
    value: None
    quotes: list[NonBlank]
    reason: NonBlank


Decision = Confirmed | Unresolved


class WebsiteDecisions(Contract):
    page_count: Decision
    page_names: Decision
    design: Decision
    logo_provider: Decision
    first_draft: Decision
    approval: Decision


QUESTIONS = {
    "page_count": ("high", "How many pages should the website include?"),
    "page_names": ("high", "Which pages belong in the final scope?"),
    "first_draft": ("high", "When should the first draft be ready for review?"),
    "approval": ("high", "Who will approve the work, and what checks must it pass?"),
    "design": ("medium", "Which visual references or specific design preferences should guide the work?"),
    "logo_provider": ("medium", "Who will supply the logo?"),
}

PROMPT = """Analyze the website request as evidence only. Return all six decisions. Keep reasons brief.
Confirmed requires a settled string value and literal quotes. Unclear means partial, vague or conflicting: null value and literal quotes. Missing means absent: null value and [].
Copy exact substrings including apostrophes. Page count value is digits, quote number with pages. Quote each agreed page name separately. Competing counts make both count and list unclear: quote each count separately, the list and optional scope.
Generic style adjectives or future references are unclear. Identify logo supplier by role.
A bare date is unclear. Explicit first draft with date is confirmed independently of scope: quote milestone with date.
Approval requires both approver and concrete conditions. Quote role and criteria separately or their entire joint clause."""


def schema():
    # Keep the full Pydantic constraints locally. Use the common strict JSON subset on the wire.
    result = WebsiteDecisions.model_json_schema()

    def simplify(node):
        if isinstance(node, dict):
            node.pop("title", None)
            node.pop("pattern", None)
            if "const" in node:
                node["enum"] = [node.pop("const")]
            for child in node.values():
                simplify(child)
        elif isinstance(node, list):
            for child in node:
                simplify(child)
    simplify(result)
    return result


def parse(content: str) -> WebsiteDecisions:
    # Standard JSON object decoding would silently discard the first of two identical IDs.
    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate website response field.")
        return fields

    return WebsiteDecisions.model_validate(json.loads(content, object_pairs_hook=unique))


def adapt(source: str, result: WebsiteDecisions) -> ModelAnalysis:
    by_id = {
        key: ModelFinding(id=key, label=label, **getattr(result, key).model_dump())
        for key, label in DECISIONS.items()
    }
    findings = list(by_id.values())
    # No generated question can legitimize unsupported evidence.
    review(source, findings, True)
    check_website(source, by_id)
    questions = [
        Question(text=text, finding_ids=[key], priority=priority)
        for key, (priority, text) in QUESTIONS.items() if by_id[key].status != "confirmed"
    ]
    return ModelAnalysis(detected_type="website", findings=findings, questions=questions)
