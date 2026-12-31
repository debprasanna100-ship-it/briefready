"""Hybrid orchestration: model candidate contract, reconciliation, and question generation.

Server rules verify explicit facts; the model reviews nuanced/unresolved decisions
and may submit literal counterevidence. Public AnalysisResponse remains unchanged.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Literal

from pydantic import Field

from . import evidence, general, rules
from .drafts import build_draft
from .schemas import (
    AnalysisRequest,
    AnalysisResponse,
    Contract,
    ModelFinding,
    NonBlank,
    ProjectType,
    Question,
)
from .scoring import DECISIONS, readiness

DecisionId = Literal[
    "page_count",
    "page_names",
    "design",
    "logo_provider",
    "first_draft",
    "approval",
]

PRIORITIES = {"high": 0, "medium": 1, "low": 2}


class ReviewError(ValueError):
    """Only fixed category names may enter diagnostics. Details stay local."""

    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(message)

DEFAULT_QUESTIONS: dict[str, tuple[Literal["high", "medium", "low"], str]] = {
    "page_count": ("high", "How many pages should the website include?"),
    "page_names": ("high", "Which pages belong in the final scope?"),
    "first_draft": ("high", "When should the first draft be ready for review?"),
    "approval": ("high", "Who will approve the work, and what checks must it pass?"),
    "design": ("medium", "Which visual references or specific design preferences should guide the work?"),
    "logo_provider": ("medium", "Who will supply the logo?"),
}

_APOST = r"['’]"
_CONTRA_NEGATION = re.compile(
    rf"\b(?:won{_APOST}t|will\s+not|don{_APOST}t|do\s+not|doesn{_APOST}t|does\s+not|can{_APOST}t|cannot|"
    r"not|never|no\s+longer|without|avoid|skip|instead|actually|unless|cancel|drop|remove|exclude)\b",
    re.I,
)
_CONTRA_CONDITIONAL = re.compile(
    r"\b(?:if|might|may|could|maybe|perhaps|possibly|optionally|optional|tentative(?:ly)?|pending|depending|tbd)\b",
    re.I,
)
_LOGO_WORDS = re.compile(r"\b(?:logo|brand\s+mark|wordmark|designer|agency|provide|supply|send|deliver)\b", re.I)
_DRAFT_WORDS = re.compile(r"\b(?:draft|version|mockup|preview|due|by|on|before|monday|tuesday|wednesday|thursday|friday|saturday|sunday|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|\d{1,2}[/-]\d{1,2}|\d{4}-\d{2}-\d{2})\b", re.I)
_PAGE_WORDS = re.compile(r"\b(?:pages?|home|about|contact|menu|gallery|pricing|faq|services?|team|blog|shop|portal|ordering|add|include|extra|another|also)\b", re.I)
_SUPERSESSION_CHECK = re.compile(
    r"\b(?:instead\s+of|rather\s+than|changed\s+from|updated\s+from|originally|previously|forget\s+the|drop\s+the|ignore\s+the)\b",
    re.I,
)


class CandidateFinding(Contract):
    id: NonBlank
    label: NonBlank
    status: Literal["confirmed", "unclear", "missing"]
    value: NonBlank | None
    quotes: list[NonBlank]
    reason: NonBlank


class CounterEvidence(Contract):
    id: DecisionId
    quotes: list[NonBlank] = Field(min_length=1)
    reason: NonBlank


class HybridCandidate(Contract):
    detected_type: ProjectType
    findings: list[CandidateFinding]
    counterevidence: list[CounterEvidence]


def _simplify_schema(node: object) -> None:
    if isinstance(node, dict):
        node.pop("title", None)
        node.pop("pattern", None)
        node.pop("minItems", None)
        if "const" in node:
            node["enum"] = [node.pop("const")]
        for child in node.values():
            _simplify_schema(child)
    elif isinstance(node, list):
        for child in node:
            _simplify_schema(child)


def hybrid_schema(*, general_only=False) -> dict:
    """Strict JSON Schema subset supported by Groq."""
    schema = HybridCandidate.model_json_schema()
    if general_only:
        # Do not advertise website decision IDs in an unused field. A nonempty
        # array is always rejected by the local parser or reconciliation.
        schema["properties"]["detected_type"]["enum"] = ["general"]
        schema["properties"]["counterevidence"] = {
            "type": "array", "items": {"type": "string"}, "description": "Always return []",
        }
        del schema["$defs"]["CounterEvidence"]
    _simplify_schema(schema)
    return schema


def gemini_hybrid_schema(*, general_only=False) -> dict:
    """Strict inlined JSON Schema subset supported by Gemini."""
    schema = hybrid_schema(general_only=general_only)
    defs = schema.pop("$defs", {})
    for field_name in ("findings", "counterevidence"):
        field = schema["properties"][field_name]
        items = field.get("items", {})
        if "$ref" in items:
            field["items"] = defs[items["$ref"].split("/")[-1]]
    return schema


def parse_candidate(content: str) -> HybridCandidate:
    """Decode and strictly validate a HybridCandidate, rejecting duplicate JSON keys."""
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ReviewError("duplicate_json_key", "Duplicate JSON key in model response.")
        return obj

    try:
        data = json.loads(content, object_pairs_hook=unique_object)
    except (json.JSONDecodeError, RecursionError):
        raise ReviewError("invalid_json", "Invalid JSON in model response.") from None
    return HybridCandidate.model_validate(data)


def requested_ids(observations: dict[str, rules.RuleObservation]) -> list[str]:
    """Website decision IDs requiring model contextual review."""
    return [key for key in DECISIONS if observations[key].state in ("abstain", "partial")]


def build_instructions(
    mode: str,
    observations: dict[str, rules.RuleObservation] | None,
    correction: str | None = None,
) -> str:
    """Build concise system instructions without embedding client text or raw quotes."""
    if mode == "general":
        prompt = general.instructions(False)
    else:
        review_ids = requested_ids(observations) if observations is not None else list(DECISIONS)
        settled = [
            f"{k}:{observations[k].state}"
            for k in DECISIONS
            if observations is not None and observations[k].state in ("verified", "conflict")
        ]
        target = ", ".join(review_ids) if review_ids else "none"
        prompt = (
            f"Evidence only. Mode {mode}. Brief reasons, exact literal quotes (keep apostrophes). No score/questions.\n"
            "confirmed: exact quotes + explicit string value. Otherwise value=null. "
            "unclear: quote partial evidence. missing: no evidence, quotes=[].\n"
            + (
                f"If general: only project-specific findings, counterevidence=[]. Ignore all website IDs and rules below. "
                f"If website: include every ID once, "
                f"even when missing: {target}.\n"
                if mode == "auto"
                else f"Include every ID once, even when missing: {target}.\n"
            )
            + (f"Omit rule decisions ({', '.join(settled)}) from findings.\n" if settled else "")
            + "counterevidence: [] unless literal contrary quote contradicts a verified fact.\n"
            "page_names: quote each name separately. page_count: integer string.\n"
            "design: vague/pending refs=unclear. first_draft: bare/launch date=unclear; quote explicit draft+date together.\n"
            "logo_provider: supplier role only. approval: actor+testable criteria (joint clause or 2 quotes)."
        )
    if correction:
        prompt += f"\nCorrect this: {correction}"
    return prompt


def _validate_quotes_exist(text: str, quotes: list[str]) -> list[str]:
    resolved: list[str] = []
    for quote in quotes:
        try:
            resolved.append(evidence.resolve_quote(text, quote))
        except evidence.EvidenceError as exc:
            raise ReviewError(exc.category, str(exc)) from None
    return resolved


def _validate_status_shape(status: str, value: str | None, quotes: list[str], *, recoverable=False) -> None:
    missing = status == "missing"
    if missing == bool(quotes):
        raise ReviewError("quote_status", "Supply quotes only for confirmed and unclear findings.")
    if status == "confirmed" and value is None and not recoverable:
        raise ReviewError("confirmed_without_value", "Confirmed findings need a non-null value.")
    if status != "confirmed" and value is not None:
        raise ReviewError("unresolved_with_value", "Unclear and missing findings require JSON null for value.")


def _quote_is_superseded_historical(text: str, quote: str) -> bool:
    pos = text.find(quote)
    while pos >= 0:
        prefix = text[max(0, pos - 40):pos]
        if _SUPERSESSION_CHECK.search(prefix) and not re.search(r"\bnow\b", prefix, re.I):
            return True
        pos = text.find(quote, pos + 1)
    return False


def _is_genuine_counterevidence(
    text: str,
    obs: rules.RuleObservation,
    quotes: list[str],
) -> list[str]:
    """Return literal contrary quotes that genuinely conflict with a verified rule observation.

    Unsupported overrides, duplicates of the rule's own verified span, superseded historical
    mentions, and domain-irrelevant quotes return an empty list so verified facts survive.
    """
    verified_quotes = {s.quote.strip().casefold() for s in obs.spans}
    verified_intervals = [(s.char_start, s.char_end) for s in obs.spans]
    valid_contrary: list[str] = []

    for q in dict.fromkeys(quotes):
        stripped = q.strip()
        if not stripped or stripped.casefold() in verified_quotes:
            continue
        pos = text.find(q)
        if pos < 0:
            raise ValueError("Use only exact substrings of the client request.")
        end = pos + len(q)
        # If the quote sits entirely inside the rule's own verified span, it isn't new counterevidence.
        if any(cs <= pos and end <= ce for cs, ce in verified_intervals):
            continue
        # Historical explicitly superseded phrases do not reopen the verified current value.
        if _quote_is_superseded_historical(text, q):
            continue

        if obs.id == "page_count":
            if not (_PAGE_WORDS.search(q) or evidence.counts(q)):
                continue
            q_counts = set(evidence.counts(q))
            expected = int(obs.value) if obs.value and obs.value.isdecimal() else None
            if (expected is not None and q_counts and q_counts != {expected}) or _CONTRA_CONDITIONAL.search(q) or _CONTRA_NEGATION.search(q):
                valid_contrary.append(q)
        elif obs.id == "page_names":
            if not _PAGE_WORDS.search(q):
                continue
            if _CONTRA_CONDITIONAL.search(q) or _CONTRA_NEGATION.search(q):
                valid_contrary.append(q)
        elif obs.id == "logo_provider":
            if not _LOGO_WORDS.search(q):
                continue
            if _CONTRA_NEGATION.search(q) or _CONTRA_CONDITIONAL.search(q):
                valid_contrary.append(q)
            elif obs.value:
                # Different affirmative actor supplying the logo.
                q_low = q.lower()
                if re.search(r"\b(?:provide|supply|send|deliver)\b", q_low) and obs.value.lower() not in q_low:
                    valid_contrary.append(q)
        elif obs.id == "first_draft":
            if not _DRAFT_WORDS.search(q):
                continue
            if _CONTRA_NEGATION.search(q) or _CONTRA_CONDITIONAL.search(q):
                valid_contrary.append(q)
            elif obs.value and obs.value.lower() not in q.lower():
                valid_contrary.append(q)

    return valid_contrary


def _website_questions(
    observations: dict[str, rules.RuleObservation],
    by_id: dict[str, ModelFinding],
) -> list[Question]:
    questions: list[Question] = []
    for key in DECISIONS:
        finding = by_id[key]
        if finding.status == "confirmed":
            continue
        priority, text = DEFAULT_QUESTIONS[key]
        if key == "page_count" and finding.status == "unclear":
            text = "Which total page count should we use for the final website scope?"
        elif key == "page_names" and finding.status == "unclear":
            text = "Which exact pages belong in the final scope, including any optional pages?"
        elif key == "first_draft" and finding.status == "unclear":
            if observations[key].state == "partial" and not re.search(r"\b(?:first|initial|1st)\s+draft\b", " ".join(finding.quotes), re.I):
                text = "What must be ready by the stated date, and when should the first draft be ready?"
            else:
                text = "Which first-draft date should we plan for?"
        elif key == "approval" and finding.status == "unclear":
            text = "Who will give final approval, and what specific checks must pass?"
        elif key == "design" and finding.status == "unclear":
            text = "Which visual references or specific design preferences should guide the work?"
        elif key == "logo_provider" and finding.status == "unclear":
            text = "Who will supply or create the logo?"
        questions.append(Question(text=text, finding_ids=[key], priority=priority))
    return sorted(questions, key=lambda q: PRIORITIES[q.priority])


def _merge_unique(first: list[str], second: list[str]) -> list[str]:
    return list(dict.fromkeys([*first, *second]))


def _resolve_null(text: str, obs: rules.RuleObservation, cand: CandidateFinding,
                  counter: CounterEvidence | None) -> ModelFinding:
    """Resolve an explicit JSON null. Never infer a value from the label or model reason."""
    key = obs.id
    spans = [s.quote for s in obs.spans]
    quotes = _merge_unique(spans, cand.quotes)
    contrary = counter.quotes if counter else []
    value = None
    if key == "approval":
        clause = evidence.approval_from_source(text, cand.quotes)
        if clause and not contrary:
            value, quotes = clause, [clause]
    elif spans:
        # A real substring alone is insufficient. Require a link to this
        # decision's deterministic observations before relying on their value.
        if not all(any(evidence.related_span(q, span) for span in spans) for q in cand.quotes):
            raise ReviewError("unsupported_decision", "Quote the relevant decision evidence.")
        if obs.state == "verified" and not _is_genuine_counterevidence(text, obs, contrary):
            value, quotes = obs.value, spans
    elif key == "design":
        if not all(rules.has_design_cue(q) for q in cand.quotes):
            raise ReviewError("unsupported_decision", "Supply visual design evidence.")
        # Only an explicit, standalone color directive is deterministic here.
        value = None if contrary else rules.design_directive(text, cand.quotes)
    else:
        # A rule abstention may still have relevant, incomplete context.
        cues = {
            "first_draft": re.compile(r"\b(?:draft|preview|mockup|version|deadline|due|launch)\b", re.I),
            "logo_provider": re.compile(r"\b(?:logo|wordmark|brand mark)\b", re.I),
            "page_count": re.compile(r"\bpages?\b", re.I),
            "page_names": _PAGE_WORDS,
        }
        if not all(cues[key].search(q) for q in cand.quotes):
            raise ReviewError("unsupported_decision", "No relevant decision evidence.")
    if value is None:
        if key == "design":
            quotes = evidence.relevant_design_quotes(quotes, spans)
        quotes = _merge_unique(quotes, contrary)
        reason = "The source leaves this decision uncertain or conflicting."
    else:
        reason = obs.reason if obs.state == "verified" else "Explicit requirement in the source."
    return ModelFinding(
        id=key, label=DECISIONS[key], status="confirmed" if value is not None else "unclear",
        value=value, quotes=quotes, reason=reason,
    )


def reconcile(
    request: AnalysisRequest,
    observations: dict[str, rules.RuleObservation] | None,
    candidate: HybridCandidate,
) -> AnalysisResponse:
    """Reconcile deterministic rule observations with a validated model candidate."""
    effective_type: ProjectType = candidate.detected_type if request.mode == "auto" else request.mode
    if request.mode == "auto" and general.logo_request(request.text) and effective_type != "general":
        raise ReviewError("wrong_project_type", "Logo creation requires General review.")

    # Validate unique IDs across candidate lists.
    cand_by_id: dict[str, CandidateFinding] = {}
    for item in candidate.findings:
        if item.status == "confirmed" and item.value is None:
            # Never log arbitrary IDs, including model-generated General labels.
            decision = item.id if effective_type == "website" and item.id in DECISIONS else "other"
            logging.getLogger("briefready").warning(
                "stage=reconcile category=confirmed_without_value decision=%s", decision,
            )
        if item.id in cand_by_id:
            raise ReviewError("duplicate_finding", "Return findings with unique IDs.")
        _validate_status_shape(item.status, item.value, item.quotes,
                               recoverable=effective_type == "website" and item.id in DECISIONS)
        resolved = _validate_quotes_exist(request.text, item.quotes)
        cand_by_id[item.id] = item.model_copy(update={"quotes": resolved})

    counter_by_id: dict[str, CounterEvidence] = {}
    for item in candidate.counterevidence:
        if item.id in counter_by_id:
            raise ReviewError("duplicate_counterevidence", "Return counterevidence with unique IDs.")
        resolved = _validate_quotes_exist(request.text, item.quotes)
        counter_by_id[item.id] = item.model_copy(update={"quotes": resolved})

    if effective_type == "general":
        # Discard provisional website observations in General mode.
        if not cand_by_id:
            raise ReviewError("empty_general", "Return nonempty findings for general requests.")
        if counter_by_id:
            raise ReviewError("general_counterevidence", "Counterevidence is only valid for website decisions.")
        model_findings = [
            ModelFinding(**item.model_dump()) for item in cand_by_id.values()
        ]
        scoped = general.scope(request.text, model_findings)
        if not scoped or not any(item.quotes for item in scoped):
            raise ReviewError("empty_general", "General requests need source-backed findings.")
        reviewed = evidence.review(request.text, scoped, False)
        return AnalysisResponse(
            detected_type=candidate.detected_type,
            effective_type="general",
            findings=reviewed,
            questions=general.questions(reviewed, general.logo_request(request.text)),
            readiness=None,
            draft=build_draft(reviewed, False),
        )

    # Effective mode is website.
    obs_map = observations if observations is not None else rules.extract_website(request.text)
    needed = requested_ids(obs_map)
    missing_req = [key for key in needed if key not in cand_by_id]
    if missing_req:
        raise ReviewError("missing_review", f"Missing required review for website IDs: {', '.join(missing_req)}.")
    if cand_by_id.keys() - DECISIONS.keys():
        raise ReviewError("unknown_decision", "Use only the six website decision IDs.")

    reconciled: dict[str, ModelFinding] = {}
    for key, label in DECISIONS.items():
        obs = obs_map[key]
        rule_quotes = [s.quote for s in obs.spans]
        cand = cand_by_id.get(key)
        counter = counter_by_id.get(key)

        # Candidate shape and every literal quote were checked above. Keep the
        # evidence, but discard unsupported certainty before scoring or drafting.
        if cand and cand.status == "confirmed" and cand.value is None:
            reconciled[key] = _resolve_null(request.text, obs, cand, counter)
        elif key == "design" and cand and cand.status == "confirmed":
            if not all(rules.has_design_cue(q) for q in cand.quotes):
                raise ReviewError("unsupported_decision", "Supply visual design evidence.")
            if evidence.design_is_concrete(request.text, cand.value, cand.quotes):
                focused = evidence.relevant_design_quotes(cand.quotes, [])
                reconciled[key] = ModelFinding(
                    id=key, label=label, status="confirmed", value=cand.value,
                    quotes=focused, reason=cand.reason,
                )
            else:
                focused = evidence.relevant_design_quotes(cand.quotes, rule_quotes)
                reconciled[key] = ModelFinding(
                    id=key, label=label, status="unclear", value=None,
                    quotes=focused,
                    reason="The source leaves concrete visual design requirements open.",
                )
        elif obs.state == "verified":
            assert obs.value is not None
            contrary_pool: list[str] = []
            if counter:
                contrary_pool.extend(counter.quotes)
            if cand and cand.status != "confirmed" and cand.quotes:
                contrary_pool.extend(cand.quotes)
            genuine = _is_genuine_counterevidence(request.text, obs, contrary_pool) if contrary_pool else []
            if genuine:
                reconciled[key] = ModelFinding(
                    id=key,
                    label=label,
                    status="unclear",
                    value=None,
                    quotes=_merge_unique(rule_quotes, genuine),
                    reason=(counter.reason if counter else obs.reason) + " Conflicting source evidence reopened this decision.",
                )
            else:
                reconciled[key] = ModelFinding(
                    id=key,
                    label=label,
                    status="confirmed",
                    value=obs.value,
                    quotes=_merge_unique(rule_quotes, []),
                    reason=obs.reason,
                )

        elif obs.state == "conflict":
            extra = []
            if counter:
                extra.extend(counter.quotes)
            if cand and cand.quotes:
                extra.extend(cand.quotes)
            reconciled[key] = ModelFinding(
                id=key,
                label=label,
                status="unclear",
                value=None,
                quotes=_merge_unique(rule_quotes, extra),
                reason=obs.reason,
            )

        elif obs.state == "partial":
            assert cand is not None
            if cand.status == "confirmed":
                # Allowed only if it passes shared semantic checks below.
                reconciled[key] = ModelFinding(
                    id=key,
                    label=label,
                    status="confirmed",
                    value=cand.value,
                    quotes=_merge_unique(cand.quotes, []),
                    reason=cand.reason,
                )
            elif cand.status == "missing":
                # Unsupported claim of absence cannot erase verified partial source evidence.
                reconciled[key] = ModelFinding(
                    id=key,
                    label=label,
                    status="unclear",
                    value=None,
                    quotes=_merge_unique(rule_quotes, []),
                    reason=obs.reason,
                )
            else:
                cand_quotes = cand.quotes
                if key == "design" and cand_quotes and all(rules.has_design_cue(q) for q in cand_quotes):
                    cand_quotes = evidence.relevant_design_quotes(cand_quotes, [])
                reconciled[key] = ModelFinding(
                    id=key,
                    label=label,
                    status="unclear",
                    value=None,
                    quotes=_merge_unique(rule_quotes, cand_quotes),
                    reason=cand.reason,
                )

        else:  # abstain
            assert cand is not None
            cand_quotes = cand.quotes
            if (key == "design" and cand.status == "unclear" and cand_quotes
                    and all(rules.has_design_cue(q) for q in cand_quotes)):
                cand_quotes = evidence.relevant_design_quotes(cand_quotes, [])
            reconciled[key] = ModelFinding(
                id=key,
                label=label,
                status=cand.status,
                value=cand.value,
                quotes=_merge_unique(cand_quotes, []),
                reason=cand.reason,
            )

    findings_list = list(reconciled.values())
    # Run shared evidence validation (UTF-16 spans + semantic/conflict checks).
    reviewed = evidence.review(request.text, findings_list, True, observations=obs_map)
    evidence.check_website(request.text, reconciled)

    score = readiness(reviewed)
    questions = _website_questions(obs_map, reconciled)
    return AnalysisResponse(
        detected_type=candidate.detected_type,
        effective_type="website",
        findings=reviewed,
        questions=questions,
        readiness=score,
        draft=build_draft(reviewed, True),
    )
