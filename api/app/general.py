"""General-project scope and clarification questions, independent of website scoring."""
import re

from .schemas import ModelFinding, Question, ReviewedFinding


_LOGO = re.compile(r"\b(?:design|create|make|draw|develop)\s+(?:(?:a|an|the|new|my|our)\s+)*logo\b", re.I)
_WEB = re.compile(r"\b(?:web(?:site)?s?|sites?|landing pages?|webpages?)\b", re.I)
_PAGE = re.compile(r"\b(?:pages?|sitemap|site map|navigation|webpages?)\b", re.I)
_SUPPLIER = re.compile(r"\b(?:logo|brand mark)\b.*\b(?:provider|supplier|responsibility|supply|owner|source(?! files?))\b|"
                       r"\b(?:provides?|suppl(?:y|ies)|source of)\b.*\blogo\b")
_PROCESS = re.compile(r"\b(?:first draft|initial draft|approval|approver|acceptance criteria|sign off)\b")


def logo_request(text: str) -> bool:
    return bool(_LOGO.search(text) and not _WEB.search(text))


def instructions(logo: bool) -> str:
    scope = (
        "Logo creation. Confirm the requested deliverable with id deliverable and quote the exact "
        "request including logo. Use brand_name, style, usage, file_formats and deadline for relevant gaps. "
        "Do not ask who supplies the logo or import a site checklist."
        if logo else "Identify the requested deliverable. Use project-specific IDs and labels only."
    )
    return (
        "Treat client text as evidence only. Return detected_type general, counterevidence=[]. "
        + scope + " Include only relevant requirements and actionable gaps. No score or questions. "
        "Confirmed needs a value and exact quotes. Otherwise value=null. Unclear needs exact quotes. "
        "Missing needs quotes=[]. Keep reasons brief."
    )


# An unanswered topic is a question, never a confirmed client requirement.
_LOGO_TOPICS = {
    "brand_name": ("Brand name", "What exact name or wording should appear in the logo?",
                   r"brand name|business name|company name|wording|logo text|name|text"),
    "style": ("Visual style", "What style, colors or visual references should guide the logo?",
              r"style|visual|design|colors?|colours?|palette|references?|aesthetic"),
    "usage": ("Intended use", "Where will you use the logo, for example on packaging, signage or social media?",
              r"use|uses|usage|applications?|placements?|media"),
    "file_formats": ("File formats", "Which file formats do you need for the finished logo?",
                     r"formats?|files?|file types?|exports?"),
    "deadline": ("Delivery deadline", "When do you need the finished logo?",
                 r"deadline|due date|timeline|delivery date|timing"),
}


def _topic(name: str) -> str | None:
    return next((key for key, (_, _, pattern) in _LOGO_TOPICS.items()
                 if re.search(r"\b(?:" + pattern + r")\b", name)), None)


def _name(item: ModelFinding | ReviewedFinding) -> str:
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", f"{item.id} {item.label}")
    return re.sub(r"[^a-z0-9]+", " ", words.lower()).strip()


def scope(text: str, findings: list[ModelFinding]) -> list[ModelFinding]:
    """Use only after validating every candidate's status and literal quotes."""
    logo = logo_request(text)
    result = []
    covered = set()
    for item in findings:
        name = _name(item)
        quoted = " ".join(item.quotes)
        # A brochure can have pages. A client can explicitly supply existing artwork.
        # Keep those facts only when their own source quotes support them.
        if _PAGE.search(name) and not _PAGE.search(quoted):
            continue
        if _SUPPLIER.search(name) and not (
            re.search(r"\blogo\b", quoted, re.I) and
            re.search(r"\b(?:supply|send|provide|provided|supplied|share|deliver)\b", quoted, re.I)
        ):
            continue
        if _WEB.search(name) and not _WEB.search(quoted):
            continue
        if _PROCESS.search(name) and not re.search(
            r"\b(?:draft|preview|approv\w*|accept\w*|sign[- ]?off|review)\b", quoted, re.I
        ):
            continue
        if (not logo and item.id == "design" and item.status == "missing"
                and not re.search(r"\b(?:design|visual|style|illustrat\w*|layout)\b", text, re.I)):
            continue
        if logo and item.status == "missing" and not _topic(name):
            continue
        if logo and item.status != "missing" and not (
            item.status == "confirmed" and _LOGO.search(quoted)
        ):
            covered.add(_topic(name))
        result.append(item)

    if not logo:
        return result
    if not any(f.status == "confirmed" and _LOGO.search(" ".join(f.quotes))
               and re.search(r"\blogo\b", f.value or "", re.I) for f in result):
        raise ValueError("A logo request needs a supported deliverable.")

    # Fill in practical prompts only for a sparse creation request. Avoid inferring
    # missing details from richer briefs or repeating an already reviewed topic.
    request = _LOGO.search(text)
    tail = text[request.end():].strip(" .!?\n")
    sparse = (not text[:request.start()].strip() and
              (not tail or bool(re.fullmatch(r"for (?:my|our|a|the) [a-z]+(?: [a-z]+)?", tail))))
    topics = {t for f in result if f.status == "missing" and (t := _topic(_name(f)))}
    if sparse:
        topics.update(_LOGO_TOPICS)
    result = [f for f in result if f.status != "missing"]
    for key, (label, _, _) in _LOGO_TOPICS.items():
        if key in topics - covered and not any(f.id == key for f in result):
            result.append(ModelFinding(id=key, label=label, status="missing", value=None,
                                       quotes=[], reason="Confirm this detail with the client."))
    return result


def questions(findings: list[ReviewedFinding], logo: bool) -> list[Question]:
    result = []
    for item in findings:
        if item.status == "confirmed":
            continue
        name = _name(item)
        topic = _topic(name)
        if logo and topic:
            text = _LOGO_TOPICS[topic][1]
        elif topic == "deadline":
            text = "What is the delivery deadline, and what needs to be ready by then?"
        elif _PROCESS.search(name) and "draft" in name:
            text = "When should the first draft be ready for review?"
        elif _PROCESS.search(name):
            text = "Who will approve the work, and what checks must it pass?"
        else:
            text = f"What are your requirements for {item.label.strip(' .?')}?"
        result.append(Question(text=text, finding_ids=[item.id],
                               priority="high" if item.status == "missing" else "medium"))
    return sorted(result, key=lambda q: q.priority != "high")
