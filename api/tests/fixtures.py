"""Frozen expectations for hybrid extraction and evaluation fixtures."""
from dataclasses import dataclass

from app.scoring import DECISIONS
from tests.checkpoint import CONFLICT, SIMPLE
from tests.test_analysis import SAMPLE


@dataclass(frozen=True)
class FixtureSpec:
    name: str
    text: str
    mode: str
    effective_type: str
    confirmed: frozenset[str]
    missing: frozenset[str]
    evidence_terms: dict[str, tuple[str, ...]]
    expected_values: dict[str, str]
    rule_states: dict[str, str] | None = None


def _website_spec(
    name: str,
    text: str,
    confirmed: set[str] | frozenset[str],
    missing: set[str] | frozenset[str],
    evidence_terms: dict[str, tuple[str, ...]],
    expected_values: dict[str, str],
    rule_states: dict[str, str] | None = None,
    mode: str = "auto",
) -> FixtureSpec:
    return FixtureSpec(
        name=name,
        text=text,
        mode=mode,
        effective_type="website",
        confirmed=frozenset(confirmed),
        missing=frozenset(missing),
        evidence_terms=evidence_terms,
        expected_values=expected_values,
        rule_states=rule_states,
    )


STUDIO_4OF6 = (
    "We need a 4-page website for our architecture studio. "
    "The pages will be Overview, Projects, Studio, and Inquiries. "
    "Our brand agency will provide the logo. "
    "Keep the style clean. "
    "Please deliver the initial draft by March 14."
)

CLINIC_NEGATION_1OF6 = (
    "Build a 6-page website for our clinic: Home, Services, Team, Pricing, FAQ and Contact. "
    "Add a patient portal page if funded. "
    "We won't supply the logo. "
    "We plan to launch on May 2. "
    "Dr. Patel will sign off once accessibility checks pass."
)

SUPERSESSION_5OF6 = (
    "Instead of 3 pages, make it 4 pages: Home, Pricing, FAQ, Contact. "
    "Use forest green #1B4332 headers on cream background with serif headings. "
    "We will supply the logo. "
    "First draft due April 8. "
    "Our founder will approve it."
)

PARTIAL_0OF6 = (
    "We want around 4 pages for a website, including pages such as Home and Contact. "
    "We already have a logo. "
    "Make it sleek and modern. "
    "Ready by June 1."
)

LOGO_GENERAL = "Design a logo for my bakery."
BROCHURE_GENERAL = "Write copy for a two-fold event brochure for our annual fundraiser by April 12."

FIXTURES: dict[str, FixtureSpec] = {
    "sample": _website_spec(
        name="sample",
        text=SAMPLE,
        confirmed={"page_count", "logo_provider"},
        missing={"page_names", "approval"},
        evidence_terms={
            "page_count": ("five-page",),
            "logo_provider": ("logo",),
            "design": ("modern",),
            "first_draft": ("january 20",),
        },
        expected_values={"page_count": "5"},
        rule_states={
            "page_count": "verified",
            "page_names": "abstain",
            "design": "partial",
            "logo_provider": "verified",
            "first_draft": "partial",
            "approval": "abstain",
        },
    ),
    "simple": _website_spec(
        name="simple",
        text=SIMPLE,
        confirmed={"page_count", "page_names", "logo_provider"},
        missing={"approval"},
        evidence_terms={
            "page_count": ("three-page",),
            "page_names": ("home", "menu", "contact"),
            "logo_provider": ("logo",),
            "design": ("modern",),
            "first_draft": ("january 20",),
        },
        expected_values={"page_count": "3"},
        rule_states={
            "page_count": "verified",
            "page_names": "verified",
            "design": "partial",
            "logo_provider": "verified",
            "first_draft": "partial",
            "approval": "abstain",
        },
    ),
    "conflict": _website_spec(
        name="conflict",
        text=CONFLICT,
        confirmed={"logo_provider", "first_draft", "approval"},
        missing=set(),
        evidence_terms={
            "page_count": ("five-page", "six pages"),
            "page_names": ("home", "menu", "about", "gallery", "contact", "online ordering"),
            "logo_provider": ("designer", "logo"),
            "first_draft": ("first draft", "february 10"),
            "approval": ("marketing manager", "mobile layout", "menu links"),
            "design": ("reference",),
        },
        expected_values={"first_draft": "February 10"},
        rule_states={
            "page_count": "conflict",
            "page_names": "conflict",
            "design": "partial",
            "logo_provider": "verified",
            "first_draft": "verified",
            "approval": "abstain",
        },
    ),
    "studio_4of6": _website_spec(
        name="studio_4of6",
        text=STUDIO_4OF6,
        confirmed={"page_count", "page_names", "logo_provider", "first_draft"},
        missing={"approval"},
        evidence_terms={
            "page_count": ("4-page",),
            "page_names": ("overview", "projects", "studio", "inquiries"),
            "logo_provider": ("brand agency", "logo"),
            "first_draft": ("initial draft", "march 14"),
            "design": ("clean",),
        },
        expected_values={"page_count": "4", "first_draft": "March 14"},
        rule_states={
            "page_count": "verified",
            "page_names": "verified",
            "design": "partial",
            "logo_provider": "verified",
            "first_draft": "verified",
            "approval": "abstain",
        },
    ),
    "clinic_negation_1of6": _website_spec(
        name="clinic_negation_1of6",
        text=CLINIC_NEGATION_1OF6,
        confirmed={"approval"},
        missing={"design"},
        evidence_terms={
            "page_count": ("6-page", "patient portal"),
            "page_names": ("home", "patient portal"),
            "logo_provider": ("won't supply the logo",),
            "approval": ("dr. patel", "accessibility checks"),
        },
        expected_values={},
        rule_states={
            "page_count": "conflict",
            "page_names": "conflict",
            "design": "abstain",
            "logo_provider": "partial",
            "first_draft": "abstain",
            "approval": "abstain",
        },
    ),
    "supersession_5of6": _website_spec(
        name="supersession_5of6",
        text=SUPERSESSION_5OF6,
        confirmed={"page_count", "page_names", "design", "logo_provider", "first_draft"},
        missing=set(),
        evidence_terms={
            "page_count": ("4 pages",),
            "page_names": ("home", "pricing", "faq", "contact"),
            "design": ("#1b4332", "cream background"),
            "logo_provider": ("logo",),
            "first_draft": ("first draft", "april 8"),
            "approval": ("founder",),
        },
        expected_values={"page_count": "4", "first_draft": "April 8"},
        rule_states={
            "page_count": "verified",
            "page_names": "verified",
            "design": "abstain",
            "logo_provider": "verified",
            "first_draft": "verified",
            "approval": "abstain",
        },
    ),
    "partial_0of6": _website_spec(
        name="partial_0of6",
        text=PARTIAL_0OF6,
        confirmed=set(),
        missing={"approval"},
        evidence_terms={
            "page_count": ("around 4 pages",),
            "page_names": ("home", "contact"),
            "logo_provider": ("already have a logo",),
            "first_draft": ("june 1",),
            "design": ("modern",),
        },
        expected_values={},
        rule_states={
            "page_count": "partial",
            "page_names": "partial",
            "design": "partial",
            "logo_provider": "partial",
            "first_draft": "partial",
            "approval": "abstain",
        },
    ),
    "logo": FixtureSpec(
        name="logo",
        text=LOGO_GENERAL,
        mode="auto",
        effective_type="general",
        confirmed=frozenset(),
        missing=frozenset(),
        evidence_terms={},
        expected_values={},
    ),
    "override": FixtureSpec(
        name="override",
        text=SAMPLE,
        mode="general",
        effective_type="general",
        confirmed=frozenset(),
        missing=frozenset(),
        evidence_terms={},
        expected_values={},
    ),
    "brochure_general": FixtureSpec(
        name="brochure_general",
        text=BROCHURE_GENERAL,
        mode="auto",
        effective_type="general",
        confirmed=frozenset(),
        missing=frozenset(),
        evidence_terms={},
        expected_values={},
    ),
}

ROUND_A = ("sample", "simple", "conflict", "logo")
ROUND_B = ("sample", "simple", "conflict", "logo", "studio_4of6", "clinic_negation_1of6")

# Frozen comparison cases kept outside the development rounds and model prompts.
HOLDOUT = {
    "archive": _website_spec(
        "archive", "Make a sleek 7-page website for a film archive. First draft by May 17.",
        {"page_count", "first_draft"}, {"page_names", "logo_provider", "approval"},
        {"page_count": ("7-page",), "design": ("sleek",), "first_draft": ("may 17",)},
        {"page_count": "7"},
    ),
    "orchard": _website_spec(
        "orchard", "We need a website for our orchard with 4-5 pages. Use #223344 for headings. "
        "We will supply the logo.",
        {"design", "logo_provider"}, {"first_draft", "approval"},
        {"page_count": ("4", "5"), "design": ("#223344",), "logo_provider": ("logo",)}, {},
    ),
}


def verify_fixture(name: str, result) -> None:
    """Assert an AnalysisResponse satisfies the frozen fixture specification."""
    spec = HOLDOUT[name] if name in HOLDOUT else FIXTURES[name]
    assert result.effective_type == spec.effective_type
    encoded = spec.text.encode("utf-16-le")
    for finding in result.findings:
        assert bool(finding.evidence) == (finding.status != "missing")
        for span in finding.evidence:
            assert encoded[2 * span.start:2 * span.end].decode("utf-16-le") == span.quote

    if spec.effective_type == "general":
        assert result.readiness is None
        unresolved = {f.id for f in result.findings if f.status != "confirmed"}
        assert {k for q in result.questions for k in q.finding_ids} == unresolved
        if name == "logo":
            assert result.detected_type == "general"
            confirmed = [f for f in result.findings if f.status == "confirmed"]
            assert len(confirmed) == 1 and "logo" in confirmed[0].value.lower()
            assert any("design a logo" in s.quote.lower() for s in confirmed[0].evidence)
            expected = {
                "brand_name": "name", "style": "style", "usage": "use",
                "file_formats": "format", "deadline": "when",
            }
            assert unresolved == set(expected)
            assert len(result.questions) == len(expected)
            for q in result.questions:
                assert len(q.finding_ids) == 1 and q.text.endswith("?")
                assert expected[q.finding_ids[0]] in q.text.lower()
            assert {task.id for task in result.draft.checklist} == {f.id for f in result.findings}
            output = result.model_dump_json().lower().replace("_", " ")
            for leak in ("page count", "page names", "logo provider", "website", "first draft",
                         "approval", "please clarify", "launch date"):
                assert leak not in output
        return

    by_id = {f.id: f for f in result.findings if f.id in DECISIONS}
    assert set(by_id) == set(DECISIONS)
    if name == "orchard":
        # Frozen UTF-16 intervals, including both endpoints of the range.
        expected = [(39, 40, "4"), (39, 48, "4-5 pages"), (41, 48, "5 pages")]
        for key in ("page_count", "page_names"):
            spans = by_id[key].evidence
            assert not any(s.start < 61 and s.end > 54 for s in spans), "Page evidence overlaps the color"
            assert sorted((s.start, s.end, s.quote) for s in spans) == expected
        assert any(s.start <= 54 and s.end >= 61 for s in by_id["design"].evidence)
    expected_statuses = {
        key: ("confirmed" if key in spec.confirmed else "missing" if key in spec.missing else "unclear")
        for key in DECISIONS
    }
    assert {k: by_id[k].status for k in DECISIONS} == expected_statuses
    assert result.readiness is not None
    assert result.readiness.confirmed == len(spec.confirmed)
    assert result.readiness.total == 6
    assert result.readiness.percent == round(len(spec.confirmed) * 100 / 6, 1)

    for key, val in spec.expected_values.items():
        assert by_id[key].value == val, f"{name}.{key}: expected {val!r}, got {by_id[key].value!r}"

    for key, terms in spec.evidence_terms.items():
        joined = " ".join(s.quote.lower() for s in by_id[key].evidence)
        for term in terms:
            assert term in joined, f"{name}.{key}: missing {term!r} in {joined!r}"

    unresolved = {k for k in DECISIONS if by_id[k].status != "confirmed"}
    assert {k for q in result.questions for k in q.finding_ids} == unresolved
    assert len(result.questions) == len(unresolved)
    for q in result.questions:
        assert len(q.finding_ids) == 1
        assert q.text.endswith("?")
