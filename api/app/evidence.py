import re

from .schemas import Evidence, ModelFinding, ReviewedFinding
from .scoring import DECISIONS


def review(text: str, findings: list[ModelFinding], website: bool) -> list[ReviewedFinding]:
    # Browser selection offsets count UTF-16 code units, not Python code points.
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + (2 if ord(char) > 0xFFFF else 1))

    reviewed = []
    # Bound expansion when a long input repeats the same short substring.
    remaining = 1_000_000
    for finding in findings:
        missing = finding.status == "missing"
        if missing == bool(finding.quotes):
            raise ValueError("Supply quotes only for confirmed and unclear findings.")
        if finding.status == "confirmed" and finding.value is None:
            raise ValueError("Confirmed findings need a non-null value.")
        if finding.status != "confirmed" and finding.value is not None:
            raise ValueError("Unclear and missing findings require JSON null for value.")
        spans = []
        for quote in dict.fromkeys(finding.quotes):
            start = text.find(quote)
            if start < 0:
                raise ValueError("Use only exact substrings of the client request.")
            while start >= 0:
                remaining -= len(quote) + 64
                if remaining < 0:
                    raise ValueError("Use more specific quotes to avoid excessive matches.")
                spans.append(Evidence(quote=quote, start=offsets[start], end=offsets[start + len(quote)]))
                start = text.find(quote, start + 1)
        fields = finding.model_dump(exclude={"quotes"})
        if website and finding.id in DECISIONS:
            fields["label"] = DECISIONS[finding.id]
        reviewed.append(ReviewedFinding(**fields, evidence=sorted(spans, key=lambda s: s.start)))
    return reviewed


NUMBERS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty"
).split()
PAGE_COUNT = re.compile(r"\b(\d+|" + "|".join(NUMBERS) + r")[\s-]+pages?\b", re.I)


def counts(text: str) -> set[int]:
    return {int(n) if n.isdecimal() else NUMBERS.index(n) for n in PAGE_COUNT.findall(text.lower())}


APPROVAL = re.compile(
    r"(?P<actor>[\w'’.-]+(?:\s+[\w'’.-]+){0,6}?)\s+"
    r"(?:will\s+)?(?:approves?|signs?\s+off|accepts?)\b"
    r"(?:\s+(?:it|the\s+[\w-]+))?\s+(?:once|when|after|if|provided that)\s+"
    r"(?P<condition>[^.!?;\n]+)[.!]?", re.I
)
CHECK = re.compile(
    r"\b(?:works?|passes?|meets?|matches?|loads?|renders?|functions?|complies?|"
    r"validated|verified|tested|approved|QA|tests?|checks?|audit|inspection)\b", re.I
)


def combined_approval(quote: str) -> bool:
    """Require an affirmative actor, approval action and a testable condition in one span."""
    match = APPROVAL.fullmatch(quote.strip())
    if not match:
        return False
    actor, condition = match.group("actor", "condition")
    if re.search(r"\b(?:no|not|nobody|someone|anyone|unknown|tbd|may|might|could|won't|never|if|cannot|can't)\b",
                 actor, re.I):
        return False
    if actor.lower() in {"they", "he", "she", "who", "it", "we don't know who", "one"}:
        return False
    if re.fullmatch(r"(?:it|everything|things|stuff|something)\s+(?:works?|passes?)", condition.strip(), re.I):
        return False
    return bool(CHECK.search(condition) and not re.search(
        r"\b(?:unknown|unspecified|tbd|whatever|maybe|pending|something)\b", condition, re.I
    ))


def check_website(text: str, findings: dict[str, ModelFinding]) -> None:
    count = findings["page_count"]
    names = findings["page_names"]
    approval = findings["approval"]
    draft = findings["first_draft"]
    stated = counts(text)
    if len(stated) > 1:
        separate = set()
        for quote in count.quotes:
            group = counts(quote)
            if len(group) == 1:
                separate.update(group)
        if count.status != "unclear" or names.status != "unclear" or separate != stated:
            raise ValueError("Mark conflicting counts and page list unclear. Quote both counts separately.")
    if draft.status == "confirmed" and all(
        re.fullmatch(r"(?:by\s+)?(?:[a-z]+\s+)?\d{1,2}(?:[.,/\s-]+\d{1,4})*\.?", q.strip(), re.I)
        for q in draft.quotes
    ):
        raise ValueError("Quote the first draft milestone as well as the date.")
    design = findings["design"]
    if design.status == "confirmed" and all(q.strip().lower() == "modern" for q in design.quotes):
        raise ValueError("Modern alone is an unclear style.")
    if count.status == "confirmed":
        if not re.fullmatch(r"[1-9][0-9]*", count.value):
            raise ValueError("Provide the page count as a positive integer string.")
        total = int(count.value)
        if stated and (stated != {total} or counts(" ".join(count.quotes)) != stated):
            raise ValueError("Resolve conflicting page counts or mark the count unclear.")
        if names.status == "confirmed" and len({q.strip().casefold() for q in names.quotes}) != total:
            raise ValueError("Quote every page name separately or mark the list unclear.")
    if approval.status == "confirmed":
        quotes = approval.quotes
        if len(quotes) == 1 and combined_approval(quotes[0]):
            return
        if len(quotes) != 2 or len(set(quotes)) != 2:
            raise ValueError("Approval needs evidence of both approver and acceptance criteria.")
