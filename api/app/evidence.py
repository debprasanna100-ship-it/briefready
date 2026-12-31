import re
import unicodedata

from . import rules
from .schemas import Evidence, ModelFinding, ReviewedFinding
from .scoring import DECISIONS


_TYPOGRAPHY_TABLE = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201b": "'",
    "\u02bc": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201f": '"',
    "\u2010": "-",
    "\u2011": "-",
    "\u2013": "-",
    "\u00a0": " ",
})


class EvidenceError(ValueError):
    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(message)


def _typography_units(text: str) -> list[tuple[str, int, int]]:
    units: list[tuple[str, int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        j = i + 1
        while j < n and unicodedata.combining(text[j]) > 0:
            j += 1
        norm = unicodedata.normalize("NFC", text[i:j]).translate(_TYPOGRAPHY_TABLE)
        units.append((norm, i, j))
        i = j
    return units


def _has_exact_whole_match(text: str, quote: str) -> bool:
    if not quote:
        return False
    start = text.find(quote)
    while start >= 0:
        end = start + len(quote)
        leading_split = unicodedata.combining(quote[0]) > 0
        trailing_split = end < len(text) and unicodedata.combining(text[end]) > 0
        if not leading_split and not trailing_split:
            return True
        start = text.find(quote, start + 1)
    return False


def resolve_quote(text: str, quote: str) -> str:
    """Return the exact original source substring matching quote.

    Checks exact verbatim match first. Only if that fails, allows narrowly
    defined Unicode typography equivalents (curly/straight quotes, typographic
    hyphens/en-dash, NBSP, and NFC/NFD canonical equivalence) when they map
    uniquely to a single contiguous original source span.
    """
    if not quote:
        raise EvidenceError("unsupported_quote", "Use only exact substrings of the client request.")
    if _has_exact_whole_match(text, quote):
        return quote

    text_units = _typography_units(text)
    start_at: dict[int, int] = {}
    end_at: dict[int, int] = {}
    parts: list[str] = []
    cursor = 0
    for norm, orig_start, orig_end in text_units:
        start_at[cursor] = orig_start
        parts.append(norm)
        cursor += len(norm)
        end_at[cursor] = orig_end
    norm_text = "".join(parts)
    norm_quote = "".join(norm for norm, _, _ in _typography_units(quote))
    if not norm_quote:
        raise EvidenceError("unsupported_quote", "Use only exact substrings of the client request.")

    matches: list[tuple[int, int]] = []
    idx = norm_text.find(norm_quote)
    while idx >= 0:
        end_idx = idx + len(norm_quote)
        if idx in start_at and end_idx in end_at:
            matches.append((start_at[idx], end_at[end_idx]))
        idx = norm_text.find(norm_quote, idx + 1)

    if len(matches) == 1:
        orig_start, orig_end = matches[0]
        return text[orig_start:orig_end]
    if len(matches) > 1:
        raise EvidenceError("ambiguous_quote", "Use a longer exact quote to identify the source.")
    raise EvidenceError("unsupported_quote", "Use only exact substrings of the client request.")


def _occurrences(text: str, quote: str, windows: tuple[rules.RuleSpan, ...] | None):
    """Yield Python character positions. Convert to browser offsets only after selection."""
    if not _has_exact_whole_match(text, quote):
        raise EvidenceError("unsupported_quote", "Use only exact substrings of the client request.")
    number = quote.strip().isdecimal()
    if windows is not None:
        # A range and its endpoints overlap. A page list may share the same
        # range, but neither should inherit other occurrences in the document.
        matches = set()
        for span in windows:
            if span.quote == quote:
                matches.add(span.char_start)
            elif quote in span.quote:
                for match in re.finditer(r"(?<!\w)" + re.escape(quote) + r"(?!\w)", span.quote):
                    matches.add(span.char_start + match.start())
        if matches:
            yield from sorted(matches)
            return
        if number or quote.casefold() in rules.NUMBERS:
            raise EvidenceError("ambiguous_quote", "Quote the relevant page count or list in context.")

    # Model-only evidence may have no rule observation. Never select a bare
    # number inside another token or guess between multiple unanchored hits.
    start = text.find(quote)
    selected = None
    while start >= 0:
        end = start + len(quote)
        if unicodedata.combining(quote[0]) > 0 or (end < len(text) and unicodedata.combining(text[end]) > 0):
            start = text.find(quote, start + 1)
            continue
        left, right = text[start-1:start] if start else "", text[end:end+1]
        if windows is not None or number or quote.startswith("#"):
            if ((quote[0].isalnum() and (left.isalnum() or left == "_"))
                    or (quote[-1].isalnum() and (right.isalnum() or right == "_"))
                    or (quote[0].isdigit() and left in ("#", "$", "£", "€", "₹"))):
                start = text.find(quote, start + 1)
                continue
        if number or windows is not None:
            if selected is not None:
                raise EvidenceError("ambiguous_quote", "Use a longer exact quote to identify the source.")
            selected = start
        else:
            yield start
        start = text.find(quote, start + 1)
    if selected is not None:
        yield selected


def review(text: str, findings: list[ModelFinding], website: bool, *,
           observations: dict[str, rules.RuleObservation] | None = None) -> list[ReviewedFinding]:
    # Browser selection offsets count UTF-16 code units, not Python code points.
    offsets = rules.utf16_offsets(text)
    if website and observations is None:
        observations = rules.extract_website(text)

    reviewed = []
    # Bound expansion when a long input repeats the same short substring.
    remaining = 1_000_000
    for finding in findings:
        missing = finding.status == "missing"
        if missing == bool(finding.quotes):
            raise EvidenceError("quote_status", "Supply quotes only for confirmed and unclear findings.")
        if finding.status == "confirmed" and finding.value is None:
            raise EvidenceError("confirmed_without_value", "Confirmed findings need a non-null value.")
        if finding.status != "confirmed" and finding.value is not None:
            raise EvidenceError("unresolved_with_value", "Unclear and missing findings require JSON null for value.")
        spans = []
        windows = None
        if website and finding.id in ("page_count", "page_names"):
            windows = observations[finding.id].spans
        resolved_quotes = list(dict.fromkeys(resolve_quote(text, q) for q in finding.quotes))
        for quote in resolved_quotes:
            before = len(spans)
            for start in _occurrences(text, quote, windows):
                if text[start:start + len(quote)] != quote:
                    raise EvidenceError("unsupported_quote", "The quote must match the selected source span.")
                remaining -= len(quote) + 64
                if remaining < 0:
                    raise EvidenceError("excessive_matches", "Use more specific quotes to avoid excessive matches.")
                spans.append(Evidence(quote=quote, start=offsets[start], end=offsets[start + len(quote)]))
            if len(spans) == before:
                raise EvidenceError("ambiguous_quote", "Use a longer exact quote to identify the source.")
        fields = finding.model_dump(exclude={"quotes"})
        if website and finding.id in DECISIONS:
            fields["label"] = DECISIONS[finding.id]
        reviewed.append(ReviewedFinding(**fields, evidence=sorted(spans, key=lambda s: s.start)))
    return reviewed


NUMBERS = rules.NUMBERS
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

_GENERIC_STYLE_ONLY = re.compile(
    rf"^(?:{rules._GENERIC_STYLE_WORDS}|and|or|,|\s|\.)+$",
    re.I,
)
_DESIGN_NEG_OR_HYP = re.compile(
    r"\b(?:no|not|never|avoid|without|don['’]t|do\s+not|doesn['’]t|does\s+not|"
    r"won['’]t|will\s+not|can['’]t|cannot|haven['’]t|have\s+not|might|may|could|"
    r"maybe|perhaps|possibly|tentative(?:ly)?|tbd|pending|undecided|unsure|"
    r"not\s+sure|or\s+maybe)\b",
    re.I,
)
_DESIGN_VALUE_FILLER = (
    r"(?:a|an|the|very|really|quite|super|extra|overall|general|website|site|web|"
    r"page|pages|design|style|styling|look|feel|aesthetic|vibe|tone|direction|"
    r"appearance|approach|theme|finish|branding|and|or|with|yet|but|in|of|for)"
)
_PENDING_REF_QUOTE = re.compile(
    r"\b(?:we['’]ll\s+(?:send|share|provide)|we\s+will\s+(?:send|share|provide)|"
    r"i['’]ll\s+(?:send|share|provide)|i\s+will\s+(?:send|share|provide)|"
    r"will\s+share|share\s+later|send\s+later|to\s+come|to\s+follow|tbd|pending|"
    r"not\s+ready\s+yet|still\s+working\s+on|examples?\s+later|references?\s+later)\b",
    re.I,
)
_BARE_DATE_ONLY = re.compile(
    r"^(?:ready\s+|due\s+|needed\s+)?(?:by\s+|on\s+|before\s+)?"
    r"(?:[a-z]+\s+)?\d{1,2}(?:st|nd|rd|th)?(?:[.,/\s-]+\d{1,4})*\.?$"
    r"|^(?:ready\s+|due\s+|needed\s+)?(?:by\s+|on\s+|before\s+)?"
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\.?$",
    re.I,
)
_LAUNCH_ONLY = re.compile(
    r"\b(?:launch|launching|go\s+live|go-live|goes\s+live|live\s+date|final\s+delivery|publish|release)\b",
    re.I,
)
_DRAFT_MILESTONE = re.compile(
    r"\b(?:first|initial|1st)\s+(?:draft|version|mockup|preview|round)\b",
    re.I,
)
_NEG_OR_HYP = re.compile(
    r"\b(?:no|not|never|won['’]t|will\s+not|don['’]t|do\s+not|doesn['’]t|does\s+not|"
    r"can['’]t|cannot|might|may|could|maybe|perhaps|possibly|tentative(?:ly)?|tbd)\b",
    re.I,
)
_BAD_APPROVAL_ACTOR = re.compile(
    r"\b(?:no|not|nobody|someone|anyone|somebody|unknown|tbd|may|might|could|won['’]t|will\s+not|never|if|cannot|can['’]t)\b",
    re.I,
)
_VAGUE_CONDITION = re.compile(
    r"\b(?:unknown|unspecified|tbd|whatever|maybe|pending|something|looks?\s+good|ready|happy|satisfied|nice)\b",
    re.I,
)
_LOGO_POSSESS = re.compile(r"\b(?:already\s+have|have|has|own|owns|got)\s+(?:a|an|the|our|my|their)?\s*logo\b", re.I)
_LOGO_SUPPLY = re.compile(r"\b(?:provide|supply|send|share|deliver|furnish|provided|supplied|sent|shared|delivered|hand\s+over|upload|email)\b", re.I)


def combined_approval(quote: str) -> bool:
    """Require an affirmative actor, approval action and a testable condition in one span."""
    match = APPROVAL.fullmatch(quote.strip())
    if not match:
        return False
    actor, condition = match.group("actor", "condition")
    if _BAD_APPROVAL_ACTOR.search(actor):
        return False
    if actor.lower() in {"they", "he", "she", "who", "it", "we don't know who", "one"}:
        return False
    if re.fullmatch(r"(?:it|everything|things|stuff|something)\s+(?:works?|passes?)", condition.strip(), re.I):
        return False
    return bool(CHECK.search(condition) and not _VAGUE_CONDITION.search(condition))


_APPROVAL_ACTION = re.compile(r"\b(?:approves?|signs?\s+off|accepts?)\b", re.I)
_APPROVAL_CONTEXT = re.compile(r"\b(?:approval|approvers?|sign-off|acceptance criteria)\b", re.I)


def related_span(quote: str, span: str) -> bool:
    """Require containment at word boundaries, not a coincidental substring."""
    short, long = sorted((quote.strip(" .!"), span.strip(" .!")), key=len)
    return bool(re.search(r"\w", short) and re.search(r"(?<!\w)" + re.escape(short) + r"(?!\w)", long))


def approval_from_source(text: str, quotes: list[str]) -> str | None:
    """Recover only a single affirmative approval clause supported by the supplied spans."""
    clauses = []
    for sentence in re.split(r"(?<!\bDr)\.\s+|[;!\n]+", text):
        action = _APPROVAL_ACTION.search(sentence)
        if action:
            # Isolate the actor after a separate milestone, retaining the full condition.
            prefix = re.split(r",\s+and\s+", sentence[:action.start()], flags=re.I)[-1]
            clauses.append((sentence, (prefix + sentence[action.start():]).strip()))
        elif _APPROVAL_CONTEXT.search(sentence):
            clauses.append((sentence, sentence.strip()))
    if not clauses or not all(
        any(related_span(q, s) for _, s in clauses)
        for q in quotes
    ):
        raise EvidenceError("unsupported_approval", "Evidence must relate to an approval action.")
    if len(clauses) != 1 or len(_APPROVAL_ACTION.findall(text)) != 1:
        return None
    sentence, clause = clauses[0]
    if re.search(r"\b(?:if|unless|either|or|instead|possibly|perhaps|depending|tentative|would|should|"
                 r"previously|originally|formerly|proposed|pending|suppose|imagine)\b",
                 sentence, re.I) or _NEG_OR_HYP.search(rules.without_dates(sentence)):
        return None
    match = APPROVAL.fullmatch(clause)
    if not match or not combined_approval(clause):
        return None
    actor = re.sub(r"^(?:our|the|my)\s+", "", match["actor"], flags=re.I)
    condition = re.sub(r"^the\s+", "", match["condition"].strip(), flags=re.I)
    if not all(any(part in q and related_span(part, q) for q in quotes) for part in (actor, condition)):
        return None
    if not re.search(r"\b(?:works?|pass(?:es)?|meets?|match(?:es)?|loads?|renders?|functions?|complies|"
                     r"validated|verified|tested)\b", condition, re.I):
        return None
    return clause


def _enclosing_clause(text: str, quote: str) -> str:
    pos = text.find(quote)
    if pos < 0:
        return quote
    left = max(
        text.rfind(".", 0, pos),
        text.rfind("!", 0, pos),
        text.rfind("?", 0, pos),
        text.rfind(";", 0, pos),
        text.rfind("\n", 0, pos),
    )
    c_start = left + 1 if left >= 0 else 0
    end = pos + len(quote)
    ends = [p for sep in (".", "!", "?", ";", "\n") if (p := text.find(sep, end)) >= 0]
    c_end = min(ends) if ends else len(text)
    return text[c_start:c_end]


def _two_quote_approval_valid(text: str, quotes: list[str]) -> bool:
    if len(quotes) != 2 or len(set(quotes)) != 2:
        return False
    has_actor = False
    has_check = False
    for q in quotes:
        stripped = q.strip()
        if not stripped:
            return False
        clause = _enclosing_clause(text, q)
        if _BAD_APPROVAL_ACTOR.search(stripped):
            return False
        if CHECK.search(stripped) and not _VAGUE_CONDITION.search(stripped):
            if re.fullmatch(r"(?:it|everything|things|stuff|something)\s+(?:works?|passes?)", stripped, re.I):
                continue
            has_check = True
        else:
            if stripped.lower() in {"they", "he", "she", "who", "it", "one", "tbd"}:
                return False
            if re.search(r"\b(?:approves?|signs?\s+off|accepts?)\b", stripped, re.I) or len(stripped.split()) <= 5:
                if _BAD_APPROVAL_ACTOR.search(clause) and re.search(r"\b(?:not|won['’]t|will\s+not|might|could|nobody)\b", clause, re.I):
                    return False
                has_actor = True
    return has_actor and has_check


_DESIGN_CLAUSE_SPLIT = re.compile(r"(?:(?<!\bDr)[.!?]+(?:\s+|$)|[;\n]+)")
_DESIGN_SENT_SPLIT = re.compile(r"(?:(?<!\bDr)[.!?]+(?:\s+|$)|\n+)")


def generic_style_only(quotes: list[str]) -> bool:
    return all(_GENERIC_STYLE_ONLY.fullmatch(q.strip()) for q in quotes)


def vague_design_value(value: str | None) -> bool:
    if not value:
        return True
    if _PENDING_REF_QUOTE.search(value) or _DESIGN_NEG_OR_HYP.search(rules.without_dates(value)):
        return True
    if rules._CONCRETE_DESIGN_CUE.search(value):
        return False
    remainder = re.sub(rf"\b(?:{rules._GENERIC_STYLE_WORDS}|{_DESIGN_VALUE_FILLER})\b", "", value, flags=re.I)
    remainder = re.sub(r"[\s,.;:!?'\"()&/\-]+", "", remainder)
    return not bool(remainder)


def _design_clauses_in_text(text: str, quote: str) -> list[str]:
    clauses = [c.strip() for c in _DESIGN_CLAUSE_SPLIT.split(text) if c.strip()]
    matched = [c for c in clauses if quote in c]
    if matched:
        return matched
    return [c.strip() for c in _DESIGN_CLAUSE_SPLIT.split(quote) if c.strip()]


def _clause_has_concrete_design(clause: str) -> bool:
    return bool(
        rules._CONCRETE_DESIGN_CUE.search(clause)
        and not _PENDING_REF_QUOTE.search(clause)
        and not rules._PENDING_REF.search(clause)
        and not _DESIGN_NEG_OR_HYP.search(rules.without_dates(clause))
    )


def design_is_concrete(text: str, value: str | None, quotes: list[str]) -> bool:
    if not quotes or vague_design_value(value):
        return False
    for q in quotes:
        quote_clauses = [c.strip() for c in _DESIGN_CLAUSE_SPLIT.split(q) if c.strip()]
        if not any(_clause_has_concrete_design(c) for c in quote_clauses):
            continue
        if any(_clause_has_concrete_design(c) for c in _design_clauses_in_text(text, q)):
            return True
    return False


def relevant_design_quotes(cand_quotes: list[str], rule_quotes: list[str]) -> list[str]:
    """Narrow overbroad design quotes to legitimate, relevant exact source spans."""
    extracted: list[str] = []
    for q in dict.fromkeys(cand_quotes):
        if generic_style_only([q]):
            extracted.append(q)
            continue
        for seg in _DESIGN_SENT_SPLIT.split(q):
            seg = seg.strip()
            if not seg or not rules.has_design_cue(seg):
                continue
            pending = [m.group(0) for m in rules._PENDING_REF.finditer(seg)]
            if pending:
                extracted.extend(pending)
            elif _PENDING_REF_QUOTE.search(seg) or rules._CONCRETE_DESIGN_CUE.search(seg):
                parts = [part.strip() for part in seg.split(";") if part.strip()]
                kept = [part for part in parts if rules.has_design_cue(part)]
                extracted.extend(kept or [seg])
            else:
                extracted.extend(m.group(0) for m in rules._GENERIC_STYLE_PHRASE.finditer(seg))
    return list(dict.fromkeys([*rule_quotes, *extracted]))


def check_website(text: str, findings: dict[str, ModelFinding]) -> None:
    resolved = {
        key: finding.model_copy(update={"quotes": [resolve_quote(text, q) for q in finding.quotes]})
        for key, finding in findings.items()
    }
    count = resolved["page_count"]
    names = resolved["page_names"]
    approval = resolved["approval"]
    draft = resolved["first_draft"]
    design = resolved["design"]
    logo = resolved["logo_provider"]

    stated = set(rules.active_counts(text))
    if len(stated) > 1:
        separate = rules.quoted_ranges(count.quotes)
        for quote in count.quotes:
            group = counts(quote)
            if len(group) == 1:
                separate.update(group)
        if count.status != "unclear" or names.status != "unclear" or separate != stated:
            raise EvidenceError("page_count_conflict", "Mark conflicting counts and page list unclear. Quote both counts separately.")

    if draft.status == "confirmed":
        if all(_BARE_DATE_ONLY.fullmatch(q.strip()) for q in draft.quotes):
            raise EvidenceError("draft_milestone", "Quote the first draft milestone as well as the date.")
        joined_draft = " ".join(draft.quotes)
        if _LAUNCH_ONLY.search(joined_draft) and not _DRAFT_MILESTONE.search(joined_draft):
            raise EvidenceError("draft_launch", "A launch or final delivery date cannot confirm the first draft.")
        if not _DRAFT_MILESTONE.search(joined_draft):
            raise EvidenceError("draft_milestone", "Quote the first draft milestone as well as the date.")
        if any(_NEG_OR_HYP.search(rules.without_dates(q)) for q in draft.quotes):
            raise EvidenceError("draft_tentative", "Negated or tentative first draft dates cannot be confirmed.")

    if design.status == "confirmed":
        if all(_PENDING_REF_QUOTE.search(q) for q in design.quotes):
            raise EvidenceError("design_pending", "Pending design references cannot confirm design expectations.")
        if not design_is_concrete(text, design.value, design.quotes):
            raise EvidenceError("design_vague", "Design confirmation requires concrete, non-pending visual specifications.")

    if logo.status == "confirmed":
        for q in logo.quotes:
            clause = _enclosing_clause(text, q)
            if _NEG_OR_HYP.search(q) or (
                _NEG_OR_HYP.search(clause) and re.search(r"\b(?:won['’]t|will\s+not|don['’]t|do\s+not|not|no|if|might|could|maybe)\b", clause, re.I)
            ):
                raise EvidenceError("logo_conditional", "Negated or conditional logo statements cannot confirm a provider.")
            if _LOGO_POSSESS.search(q) and not _LOGO_SUPPLY.search(q):
                raise EvidenceError("logo_possession", "Logo possession alone cannot confirm who supplies the logo.")

    if count.status == "confirmed":
        if not re.fullmatch(r"[1-9][0-9]*", count.value):
            raise EvidenceError("page_count_format", "Provide the page count as a positive integer string.")
        total = int(count.value)
        if stated and (stated != {total} or counts(" ".join(count.quotes)) != stated):
            raise EvidenceError("page_count_mismatch", "Resolve conflicting page counts or mark the count unclear.")
        if names.status == "confirmed" and len({q.strip().casefold() for q in names.quotes}) != total:
            raise EvidenceError("page_list_mismatch", "Quote every page name separately or mark the list unclear.")

    if approval.status == "confirmed":
        quotes = approval.quotes
        if len(quotes) == 1 and combined_approval(quotes[0]):
            return
        if not _two_quote_approval_valid(text, quotes):
            raise EvidenceError("approval_criteria", "Approval needs evidence of both approver and acceptance criteria.")
