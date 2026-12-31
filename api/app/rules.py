"""Deterministic server-side website fact extraction.

Never infers absence from a failed pattern match; abstains when uncertain.
Never logs or persists source text or quotes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

RuleState = Literal["verified", "partial", "conflict", "abstain"]


@dataclass(frozen=True)
class RuleSpan:
    quote: str
    start: int       # UTF-16 code unit start (inclusive)
    end: int         # UTF-16 code unit end (exclusive)
    char_start: int  # Python code point start (inclusive)
    char_end: int    # Python code point end (exclusive)


@dataclass(frozen=True)
class RuleObservation:
    id: str
    state: RuleState
    value: str | None
    spans: tuple[RuleSpan, ...]
    reason: str


NUMBERS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty"
).split()
_NUM_ALT = r"\d+|" + "|".join(NUMBERS)

_TENTATIVE_WORD = r"(?:maybe|around|about|roughly|approximately|approx\.?|at least|up to|possibly|perhaps|say)"
_RANGE_PAGES = re.compile(
    rf"\b(?:{_TENTATIVE_WORD}\s+)?(?P<a>{_NUM_ALT})\s*(?:-|to|or)\s*(?P<b>{_NUM_ALT})[\s-]+pages?\b",
    re.I,
)
_COUNT_PAGES = re.compile(
    rf"\b(?:(?P<mod>{_TENTATIVE_WORD})\s+)?(?P<n>{_NUM_ALT})[\s-]+pages?\b",
    re.I,
)
_NON_WEBSITE_UNIT = re.compile(
    r"^\s*(?:pdf|brochure|deck|presentation|document|doc|report|flyer|leaflet|pamphlet|booklet|catalog|catalogue|ebook|menu|slide)\b",
    re.I,
)
_NON_WEBSITE_PREFIX = re.compile(
    r"\b(?:competitor|competitor's|competitor’s|example|sample|version|draft|pdf|brochure|document|report|booklet|old|existing|current)\s+(?:has\s+|is\s+|was\s+|of\s+|a\s+|an\s+|the\s+)?$",
    re.I,
)
_NEGATED_COUNT_PREFIX = re.compile(
    r"\b(?:not|never|no|avoid|skip|without|don't\s+want|do\s+not\s+want|don't\s+need|do\s+not\s+need|doesn't\s+need|isn't|is\s+not|won't\s+be|will\s+not\s+be|no\s+longer)\s+(?:a\s+|an\s+|the\s+|making\s+it\s+|building\s+|having\s+)?$",
    re.I,
)
_SUPERSEDED_PREFIX = re.compile(
    r"\b(?:instead\s+of|rather\s+than|changed\s+from|updated\s+from|moving\s+from|originally|previously|forget\s+the|drop\s+the|ignore\s+the|used\s+to\s+be)\s+(?:a\s+|an\s+|the\s+)?$",
    re.I,
)
_SUPERSEDED_SUFFIX = re.compile(
    r"^[^.!?\n]{0,40}\b(?:to|now|instead|updated\s+to|changed\s+to|make\s+it|we\s+need|build|let['’]s\s+do|go\s+with)\s+(?:a\s+|an\s+|the\s+)?(?:" + _NUM_ALT + r")[\s-]+pages?\b",
    re.I,
)
_SUPERSESSION_CUE = re.compile(
    r"\b(?:instead\s+of|rather\s+than|changed\s+from|updated\s+from|originally|previously|no\s+longer|forget\s+the|drop\s+the)\b",
    re.I,
)
_OPTIONAL_SCOPE = re.compile(
    r"(?:(?:actually|also|plus|and)[,\s]+)?(?:we\s+)?(?:"
    r"(?:might|may|could|possibly|perhaps|optionally)\s+(?:also\s+)?(?:need|want|add|include)\s+(?:an?\s+|the\s+)?[^.!?;,\n]+?\bpages?\b"
    r"|optionally\s+(?:add|include)\s+(?:an?\s+|the\s+)?[^.!?;,\n]+?\b(?:pages?|shop|store|blog|portal|booking|checkout|section)\b"
    r"|(?:add|include)\s+(?:an?\s+|the\s+)?[^.!?;,\n]+?\b(?:pages?|shop|store|blog|portal|booking|checkout|section)\b\s+(?:if|once|when|depending|pending|later|optionally)[^.!?;,\n]*"
    r"|(?:if|when)\s+(?:funded|approved|needed|budget\s+allows|time\s+allows|possible)[^.!?;,\n]*\b(?:add|include)\s+[^.!?;,\n]+?\b(?:pages?|shop|store|blog|portal|booking|checkout|section)\b"
    r")",
    re.I,
)

# Page name list extraction
_LIST_CUES = (
    re.compile(r"\b(?:the\s+)?pages?\s+(?:are|will\s+be|should\s+be|include|including|such\s+as|like)\s*:?\s*(?P<items>[^.!?\n]+)", re.I),
    re.compile(r"\bpages?\s*:\s*(?P<items>[^.!?\n]+)", re.I),
    re.compile(r"\b(?:" + _NUM_ALT + r")[\s-]+pages?\s+(?:web)?site[^.!?\n:]{0,50}:\s*(?P<items>[^.!?\n]+)", re.I),
    re.compile(r"\b(?:" + _NUM_ALT + r")[\s-]+pages?\s+(?:web)?site[^.!?\n(]{0,40}\((?P<items>[^)\n]+)\)", re.I),
    re.compile(r"\b(?:web)?site\s+(?:with|having)\s+(?:the\s+)?(?:following\s+)?pages?\s*:?\s*(?P<items>[^.!?\n]+)", re.I),
    re.compile(r"\b(?:" + _NUM_ALT + r")[\s-]+pages?\s*:\s*(?P<items>[^.!?\n]+)", re.I),
)
_BULLET_LIST = re.compile(r"\bpages?\s*:?\s*\n(?P<items>(?:\s*[-*•]\s+[^\n]+(?:\n|$))+)", re.I)
_PARTIAL_LIST_CUE = re.compile(
    r"\b(?:such\s+as|including|include|includes|for\s+example|e\.g\.|like|etc\.?|and\s+more|and\s+others|among\s+others|at\s+least|some\s+of)\b",
    re.I,
)
_NON_PAGE_ITEM = re.compile(r"^(?:etc\.?|and\s+more|more|others|tbd|maybe|possibly|perhaps|some|a\s+few|various)$", re.I)
_ITEM_SPLIT = re.compile(r"\s*(?:,|;|/|\band\b|&)\s*", re.I)
_COUNT_WORD_MAP = {word: i for i, word in enumerate(NUMBERS)}

# Logo ownership extraction
_APOST = r"['’]"
_LOGO_NEGATION = re.compile(
    rf"\b(?:won{_APOST}t|will\s+not|don{_APOST}t|do\s+not|doesn{_APOST}t|does\s+not|can{_APOST}t|cannot|not|never|no|nobody|neither)\b",
    re.I,
)
_LOGO_CONDITIONAL = re.compile(
    r"\b(?:might|may|could|maybe|perhaps|possibly|if|unless|whether|probably|likely|hopefully|pending|tbd)\b",
    re.I,
)
_LOGO_SUPPLY_VERB = r"(?:provide|supply|send|share|deliver|furnish|hand\s+over|upload|email)"
_LOGO_POSSESS_ONLY = re.compile(
    r"\b(?:already\s+have|have|has|own|owns|got)\s+(?:a|an|the|our|my|their)?\s*logo\b",
    re.I,
)
_LOGO_DESIGN_REQUEST = re.compile(r"\b(?:design|create|make|build|draw)\s+(?:a|an|the|our|my)?\s*logo\b", re.I)
_LOGO_ACTIVE_FIRST = re.compile(
    rf"\b(?P<actor>I{_APOST}ll|I\s+will|I{_APOST}m\s+going\s+to|I\s+am\s+going\s+to|I\s+can|"
    rf"We{_APOST}ll|We\s+will|We{_APOST}re\s+going\s+to|We\s+are\s+going\s+to|We\s+can|"
    rf"I{_APOST}m\s+(?:providing|supplying|sending)|We{_APOST}re\s+(?:providing|supplying|sending))"
    rf"\s+(?:also\s+|happily\s+|gladly\s+)?{_LOGO_SUPPLY_VERB}\s+(?:you\s+)?(?:the|our|my|a)\s+logo(?:\s+files?)?\b",
    re.I,
)
_LOGO_ACTIVE_ROLE = re.compile(
    rf"\b(?P<actor>(?:our|my|the|their)\s+(?:in-house\s+)?(?:[\w-]+(?:\s+[\w-]+){{0,2}})|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
    rf"\s+(?:will|is\s+going\s+to|are\s+going\s+to|can)\s+(?:also\s+)?{_LOGO_SUPPLY_VERB}\s+(?:you\s+)?(?:the|our|my|their|a)\s+logo(?:\s+files?)?\b",
    re.I,
)
_LOGO_PASSIVE = re.compile(
    rf"\b(?:the\s+|our\s+|my\s+)?logo(?:\s+files?)?\s+(?:will\s+be|is\s+being|are\s+being|is\s+to\s+be)\s+(?:provided|supplied|sent|shared|delivered)\s+by\s+(?P<actor>[^.!?,;\n]+)",
    re.I,
)
_LOGO_NEG_CLAUSE = re.compile(
    rf"\b(?:(?:we|i|they|our\s+[\w-]+(?:\s+[\w-]+)?)\s+(?:won{_APOST}t|will\s+not|don{_APOST}t|do\s+not|can{_APOST}t|cannot|never)\s+(?:be\s+able\s+to\s+)?(?:{_LOGO_SUPPLY_VERB}|have)\s+(?:a\s+|the\s+|our\s+|my\s+)?logo(?:\s+files?)?|"
    r"no\s+logo(?:\s+(?:yet|available|ready|provided|supplied))?)\b",
    re.I,
)
_LOGO_COND_CLAUSE = re.compile(
    rf"\b(?:we|i|they|our\s+[\w-]+(?:\s+[\w-]+)?)\s+(?:might|may|could|probably\s+will|plan\s+to)\s+(?:be\s+able\s+to\s+)?{_LOGO_SUPPLY_VERB}\s+(?:a\s+|the\s+|our\s+|my\s+)?logo(?:\s+files?)?(?:\s+if\s+[^.!?,;\n]+)?",
    re.I,
)

# First-draft date extraction
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_WEEKDAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_DATE_EXPR = (
    rf"(?:{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:,?\s+\d{{4}})?"
    rf"|\d{{4}}-\d{{2}}-\d{{2}}"
    rf"|\d{{1,2}}[/-]\d{{1,2}}(?:[/-]\d{{2,4}})?"
    rf"|{_WEEKDAY})"
)
_MILESTONE = r"(?:first|initial|1st)\s+(?:draft|version|mockup|preview|round)"
_DRAFT_DATE_FORWARD = re.compile(
    rf"\b(?P<ms>{_MILESTONE})(?:\s+(?:is|will\s+be|should\s+be))?(?:\s+(?:due|ready|needed|delivered|sent))?(?:\s+(?:by|on|before|for|due|at))?\s+(?P<date>{_DATE_EXPR})\b",
    re.I,
)
_DRAFT_DATE_REVERSE = re.compile(
    rf"\b(?:by|on|before)\s+(?P<date>{_DATE_EXPR})\s+(?:for\s+)?(?:the\s+)?(?P<ms>{_MILESTONE})\b",
    re.I,
)
_BARE_DATE = re.compile(
    rf"\b(?:(?:ready|due|needed|finished|completed|done)\s+)?(?:by|on|before|due)\s+(?P<date>{_DATE_EXPR})\b",
    re.I,
)
_LAUNCH_CUE = re.compile(
    r"\b(?:launch|launching|go\s+live|go-live|goes\s+live|live\s+date|final\s+delivery|final\s+site|final\s+handoff|publish|release)\b",
    re.I,
)
_DATE_NEG_OR_TENTATIVE = re.compile(
    rf"\b(?:not|won{_APOST}t|will\s+not|never|maybe|might|may|could|probably|possibly|perhaps|around|roughly|approximately|tentative(?:ly)?|if|unless|tbd)\b",
    re.I,
)

# Design partial cues (rules never verify design!)
_GENERIC_STYLE_WORDS = (
    r"(?:modern|clean|sleek|minimal|minimalist|simple|fresh|nice|professional|"
    r"stylish|contemporary|bold|elegant|cool|trendy|polished|crisp|attractive|"
    r"appealing|friendly|inviting|sophisticated|premium|classy|neat|aesthetic|"
    r"beautiful|creative|engaging|welcoming|upscale|high[- ]end|corporate|"
    r"luxurious|luxury|refined|eye[- ]catching|timeless|sharp|cozy|casual|"
    r"chic|artistic|impressive|unique|dynamic|intuitive|user[- ]friendly)"
)
_PENDING_REF = re.compile(
    rf"\b(?:reference(?:\s+(?:websites?|sites?|links?|examples?|designs?))?\s+(?:we{_APOST}ll|we\s+will|i{_APOST}ll|i\s+will|to)\s+(?:send|share|provide|follow)|"
    rf"(?:examples?|inspiration|mood\s*board|references?)\s+(?:we{_APOST}ll|we\s+will|i{_APOST}ll|i\s+will)\s+(?:send|share|provide)\s*(?:you|later|soon)?|"
    rf"follow\s+the\s+style\s+of\s+(?:the\s+)?reference\s+websites?\s+(?:we{_APOST}ll|we\s+will|i{_APOST}ll|i\s+will)\s+(?:send|share)(?:\s+you)?)\b",
    re.I,
)
_GENERIC_STYLE_PHRASE = re.compile(
    rf"\b{_GENERIC_STYLE_WORDS}(?:(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or|yet|but)\s+){_GENERIC_STYLE_WORDS})*\b",
    re.I,
)
_DESIGN_COLOR_MOD = r"(?:(?:dark|light|warm|cool|deep|soft|muted|bright|pale|rich)\s+)?"
_DESIGN_COLOR_NAME = (
    r"(?:navy|crimson|emerald|forest\s+green|burgundy|charcoal|teal|amber|coral|ivory|cream|"
    r"beige|slate|pastel|black|white|red|blue|green|yellow|purple|orange|pink|gold|silver|"
    r"gray|grey|brown|tan|olive|maroon|indigo|violet|magenta|cyan|turquoise|mint|peach|sage|"
    r"terracotta|ochre|plum|sand)"
)
_DESIGN_COLOR_TOKEN = rf"{_DESIGN_COLOR_MOD}{_DESIGN_COLOR_NAME}"
_DESIGN_VISUAL_TARGET = (
    r"(?:text|copy|type|typography|fonts?|backgrounds?|bg|backdrops?|surfaces?|canvas|"
    r"headers?|headings?|titles?|subheadings?|accents?|highlights?|themes?|palettes?|"
    r"schemes?|colou?rs?|tones?|buttons?|ctas?|links?|borders?|cards?|nav(?:bar|igation)?|"
    r"footers?|sidebars?|bars?|icons?|banners?|hero(?:es)?|sections?|blocks?|badges?)"
)
_CONCRETE_DESIGN_CUE = re.compile(
    rf"(?:"
    # Color codes & palettes
    rf"#[0-9a-f]{{3}}(?:[0-9a-f]{{3}}(?:[0-9a-f]{{2}})?)?\b"
    rf"|\b(?:rgba?|hsla?|oklch|cmyk)\s*\("
    rf"|\b(?:pantone|ral)\s+[a-z0-9-]+\b"
    # Named colors paired with visual targets or contrasting colors
    rf"|\b{_DESIGN_COLOR_TOKEN}\s+{_DESIGN_VISUAL_TARGET}\b"
    rf"|\b{_DESIGN_VISUAL_TARGET}\s+(?:in|of|:)\s+{_DESIGN_COLOR_TOKEN}\b"
    rf"|\b{_DESIGN_COLOR_TOKEN}\s+(?:on|and|with|&)\s+{_DESIGN_COLOR_TOKEN}\b"
    rf"|\b(?:dark|light)\s+(?:mode|theme)\b"
    rf"|\b(?:high[- ]contrast|monochrome|grayscale|earth\s+tones?)\b"
    # Typography & explicit visual sizing
    rf"|\b(?:serif|sans-serif|slab-serif|monospace|inter|roboto|georgia|helvetica|lato|"
    rf"poppins|playfair(?:\s+display)?|open\s+sans|montserrat|plus\s+jakarta\s+sans|"
    rf"dm\s+sans|merriweather|lora|fira\s+(?:sans|code|mono)|source\s+(?:sans|serif|code)|"
    rf"nunito|raleway|oswald|work\s+sans|pt\s+(?:sans|serif)|times\s+new\s+roman|garamond|"
    rf"arial|verdana|futura|avenir|proxima\s+nova|baskerville|bodoni|ibm\s+plex|"
    rf"jetbrains\s+mono|ubuntu|rubik|manrope|space\s+grotesk)\b"
    rf"|\b(?:font\s+family|typeface|typography\s+scale)\b"
    rf"|\b(?:all[- ]caps|uppercase)\s+(?:headings?|headers?|nav(?:bar|igation)?|buttons?|labels?|titles?)\b"
    rf"|(?<!\w)\d+(?:\.\d+)?(?:px|pt|rem|em)\b"
    # Supplied concrete visual references & brand artifacts
    rf"|\bhttps?://\S+"
    rf"|\bwww\.\S+"
    rf"|(?<![@\w])[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\.(?:com|org|net|io|co|ai|dev|app|studio|design|uk|de|fr|ca|au|in|eu|me|xyz)(?:/\S*)?\b"
    rf"|\b(?:figma|sketch|adobe\s+xd|zeplin|storybook|invision)\b"
    rf"|\bcanva\s+(?:link|file|brand|kit|board)\b"
    rf"|\b(?:brand\s+(?:guidelines?|book|kit|manual|guide|bible)|style\s+guide|design\s+system|"
    rf"wireframes?|mockups?|prototypes?|mood\s*boards?)\b"
    rf"|\b(?:attached|provided|shared|included)\s+(?:pdf|designs?|files?|screenshots?|examples?|references?|deck|slides?|brand|guide)\b"
    rf"|\b(?:match|follow|keep|mirror|retain|consistent\s+with|based\s+on|same\s+(?:style|design|look)\s+as)\s+"
    rf"(?:our|the|my)?\s*(?:existing|current)\s+(?:site|website|brochure|brand(?:ing)?|identity|app|deck)\b"
    # Explicit visual & layout specifications
    rf"|\b(?:single|one|two|three|four|multi|\d+)[- ]column\s+(?:layout|grid)\b"
    rf"|\b(?:card|masonry|bento|asymmetric|modular|12[- ]column)\s+(?:grid|layout)\b"
    rf"|\bgrid\s+layout\b"
    rf"|\bsplit[- ]screen\b"
    rf"|\b(?:full[- ]bleed|full[- ]width)\s+(?:hero|banner|header|images?|photos?|photography)\b"
    rf"|\b(?:sticky|fixed)\s+(?:header|nav(?:bar|igation)?|sidebar|footer)\b"
    rf"|\bleft\s+(?:sidebar|navigation)\b"
    rf"|\btop\s+(?:navbar|navigation)\b"
    rf"|\bhamburger\s+menu\b"
    rf"|\bhero\s+(?:banner|section|image|video|carousel|slider|photography)\b"
    rf"|\b(?:rounded|sharp|square)\s+corners?\b"
    rf"|\bborder[- ]radius\b"
    rf"|\b(?:flat|line[- ]art|hand[- ]drawn|isometric)\s+(?:icons?|illustrations?)\b"
    rf"|\b(?:editorial|magazine[- ]style)\s+layout\b"
    rf"|\b(?:brutalist|neubrutalist|glassmorphism|neumorphism|swiss\s+grid)\b"
    rf")",
    re.I,
)

# Sentence/clause boundary splitter helper
_SENT_SPLIT = re.compile(r"[.!?\n]+")


def utf16_offsets(text: str) -> list[int]:
    """Map Python character index -> UTF-16 code unit offset."""
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + (2 if ord(char) > 0xFFFF else 1))
    return offsets


def make_span(text: str, offsets: list[int], char_start: int, char_end: int) -> RuleSpan:
    while char_start < char_end and text[char_start].isspace():
        char_start += 1
    while char_end > char_start and text[char_end - 1].isspace():
        char_end -= 1
    # Trim trailing punctuation that shouldn't dangle unless meaningful.
    while char_end > char_start and text[char_end - 1] in ",;:.":
        char_end -= 1
    return RuleSpan(
        quote=text[char_start:char_end],
        start=offsets[char_start],
        end=offsets[char_end],
        char_start=char_start,
        char_end=char_end,
    )


def _to_int(raw: str) -> int:
    low = raw.lower()
    return int(low) if low.isdecimal() else _COUNT_WORD_MAP[low]


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Find the enclosing sentence bounds around [start, end)."""
    left = max(text.rfind(".", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start), text.rfind("\n", 0, start))
    c_start = left + 1 if left >= 0 else 0
    candidates = [pos for sep in (".", "!", "?", "\n") if (pos := text.find(sep, end)) >= 0]
    c_end = min(candidates) if candidates else len(text)
    return c_start, c_end


def _subclause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Find the enclosing clause (including comma/semicolon/but/however) bounds."""
    left = max(
        text.rfind(".", 0, start),
        text.rfind("!", 0, start),
        text.rfind("?", 0, start),
        text.rfind(";", 0, start),
        text.rfind("\n", 0, start),
    )
    c_start = left + 1 if left >= 0 else 0
    candidates = [pos for sep in (".", "!", "?", ";", "\n") if (pos := text.find(sep, end)) >= 0]
    c_end = min(candidates) if candidates else len(text)
    return c_start, c_end


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _dedupe_spans(spans: list[RuleSpan]) -> tuple[RuleSpan, ...]:
    seen: set[tuple[int, int]] = set()
    unique: list[RuleSpan] = []
    for span in sorted(spans, key=lambda s: (s.char_start, s.char_end)):
        key = (span.char_start, span.char_end)
        if span.quote and key not in seen:
            seen.add(key)
            unique.append(span)
    return tuple(unique)


def _extract_count_matches(text: str, offsets: list[int]) -> tuple[dict[int, list[RuleSpan]], dict[int, list[RuleSpan]], list[RuleSpan], list[RuleSpan]]:
    """Return (active_counts, tentative_counts, range_spans, optional_scope_spans)."""
    active: dict[int, list[RuleSpan]] = {}
    tentative: dict[int, list[RuleSpan]] = {}
    range_spans: list[RuleSpan] = []
    range_intervals: list[tuple[int, int]] = []

    for m in _RANGE_PAGES.finditer(text):
        prefix = text[max(0, m.start() - 40):m.start()]
        suffix = text[m.end():min(len(text), m.end() + 25)]
        if _NON_WEBSITE_UNIT.search(suffix) or _NON_WEBSITE_PREFIX.search(prefix) or _NEGATED_COUNT_PREFIX.search(prefix):
            continue
        if _SUPERSEDED_PREFIX.search(prefix) and _SUPERSEDED_SUFFIX.search(text[m.end():min(len(text), m.end() + 60)]):
            continue
        span = make_span(text, offsets, m.start(), m.end())
        # In "4 or 5 pages" the unit occurs only once. Preserve the original
        # range and both literal alternatives without manufacturing "4 pages".
        range_spans.extend((span, make_span(text, offsets, *m.span("a")),
                            make_span(text, offsets, m.start("b"), m.end())))
        range_intervals.append((m.start(), m.end()))
        a, b = _to_int(m.group("a")), _to_int(m.group("b"))
        if a > 0:
            active.setdefault(a, []).append(span)
        if b > 0:
            active.setdefault(b, []).append(span)

    for m in _COUNT_PAGES.finditer(text):
        if any(_overlaps((m.start(), m.end()), iv) for iv in range_intervals):
            continue
        num = _to_int(m.group("n"))
        if num <= 0:
            continue
        prefix = text[max(0, m.start() - 45):m.start()]
        suffix = text[m.end():min(len(text), m.end() + 30)]
        after_long = text[m.end():min(len(text), m.end() + 70)]
        # Exclude non-website units/references (e.g., "2-page PDF", "competitor's 5-page site").
        if _NON_WEBSITE_UNIT.search(suffix) or _NON_WEBSITE_PREFIX.search(prefix):
            continue
        # Exclude negated/excluded counts ("not a 10-page", "don't want 10 pages").
        if _NEGATED_COUNT_PREFIX.search(prefix):
            continue
        # Exclude explicitly superseded historical counts ("instead of 3 pages, make it 4 pages").
        if _SUPERSEDED_PREFIX.search(prefix) and _SUPERSEDED_SUFFIX.search(after_long):
            continue
        # Also catch "previously 4 pages, now 6 pages" / "originally 4 pages, now 6 pages".
        if re.search(r"\b(?:originally|previously|formerly)\s+(?:a\s+|an\s+|the\s+)?$", prefix, re.I):
            if _SUPERSEDED_SUFFIX.search(after_long):
                continue
        # Catch "forget the 4 pages, we need 6 pages".
        if re.search(r"\b(?:forget|drop|ignore|cancel)\s+(?:the\s+|a\s+)?$", prefix, re.I):
            continue

        span = make_span(text, offsets, m.start(), m.end())
        if m.group("mod"):
            tentative.setdefault(num, []).append(span)
        else:
            active.setdefault(num, []).append(span)

    optional_spans: list[RuleSpan] = []
    for m in _OPTIONAL_SCOPE.finditer(text):
        optional_spans.append(make_span(text, offsets, m.start(), m.end()))

    return active, tentative, range_spans, optional_spans


def active_counts(text: str) -> dict[int, list[RuleSpan]]:
    """Return active (non-excluded, non-superseded) page counts mapped to literal UTF-16 spans.

    Includes both committed and tentative counts so conflict validators see competing alternatives
    such as 'five-page ... maybe six pages'.
    """
    offsets = utf16_offsets(text)
    committed, tentative, _, _ = _extract_count_matches(text, offsets)
    merged: dict[int, list[RuleSpan]] = {}
    for k, v in committed.items():
        merged.setdefault(k, []).extend(v)
    for k, v in tentative.items():
        merged.setdefault(k, []).extend(v)
    return merged


def quoted_ranges(quotes: list[str]) -> set[int]:
    """A standalone number only counts with its exact range and second endpoint."""
    values = set()
    for quote in quotes:
        match = _RANGE_PAGES.fullmatch(quote)
        if match and match["a"] in quotes and quote[match.start("b"):] in quotes:
            values.update((_to_int(match["a"]), _to_int(match["b"])))
    return values


def without_dates(text: str) -> str:
    # Leave modal "may" intact while removing May in actual date expressions.
    return re.sub(rf"\b{_DATE_EXPR}\b", " ", text, flags=re.I)


def _extract_page_count(text: str, offsets: list[int]) -> tuple[RuleObservation, list[RuleSpan]]:
    committed, tentative, range_spans, optional_spans = _extract_count_matches(text, offsets)
    all_distinct = set(committed) | set(tentative)

    # Keep every contextual occurrence. Re-searching a representative quote
    # later would also recover excluded mentions (prices, old scopes, PDFs).
    mentions = [sp for group in (committed, tentative) for hits in group.values() for sp in hits]
    if range_spans:
        spans = _dedupe_spans([*range_spans, *optional_spans, *mentions])
        return (
            RuleObservation("page_count", "conflict", None, spans, "Conflicting page count range stated."),
            optional_spans,
        )

    if len(all_distinct) > 1:
        return (
            RuleObservation("page_count", "conflict", None, _dedupe_spans(mentions), "Competing page counts found in request."),
            optional_spans,
        )

    if len(committed) == 1:
        num = next(iter(committed))
        if optional_spans:
            spans = _dedupe_spans([*mentions, *optional_spans])
            return (
                RuleObservation("page_count", "conflict", None, spans, "Optional extra page scope leaves total page count unsettled."),
                optional_spans,
            )
        return (
            RuleObservation("page_count", "verified", str(num), tuple(committed[num]), "Explicit page count stated without conflict."),
            optional_spans,
        )

    if len(tentative) == 1:
        return (
            RuleObservation("page_count", "partial", None, tuple(mentions), "Page count is tentative or approximate."),
            optional_spans,
        )

    return (
        RuleObservation("page_count", "abstain", None, (), "No unambiguous page count rule match."),
        optional_spans,
    )


def _clean_page_item(raw: str) -> str:
    cleaned = raw.strip(" \t\r\n-:;.,*")
    cleaned = re.sub(r"^(?:a|an|the)\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+page$", "", cleaned, flags=re.I)
    return cleaned.strip(" \t\r\n-:;.,*")


def _extract_page_list(text: str, offsets: list[int]) -> tuple[RuleSpan | None, list[RuleSpan], bool]:
    """Return (full_list_span, individual_item_spans, is_partial)."""
    # Try bulleted list first.
    m = _BULLET_LIST.search(text)
    if m:
        block_start, block_end = m.start("items"), m.end("items")
        prefix = text[max(0, m.start() - 25):m.start("items")]
        is_partial = bool(_PARTIAL_LIST_CUE.search(prefix) or _PARTIAL_LIST_CUE.search(m.group("items")))
        item_spans: list[RuleSpan] = []
        for line_m in re.finditer(r"[-*•]\s+(?P<item>[^\n]+)", m.group("items")):
            raw = line_m.group("item")
            trimmed = _clean_page_item(raw)
            if not trimmed or _NON_PAGE_ITEM.match(trimmed):
                is_partial = True
                continue
            pos = raw.find(trimmed)
            if pos >= 0:
                cs = block_start + line_m.start("item") + pos
                ce = cs + len(trimmed)
                item_spans.append(make_span(text, offsets, cs, ce))
        if item_spans:
            return make_span(text, offsets, block_start, block_end), item_spans, is_partial

    for pattern in _LIST_CUES:
        for m in pattern.finditer(text):
            items_text = m.group("items")
            items_start = m.start("items")
            items_end = m.end("items")
            # Avoid matching generic prose like "pages that convert well".
            if re.match(r"^(?:that|which|should|must|need|to\s+be|will|are\s+not|aren't|would)\b", items_text.strip(), re.I):
                continue
            # Check cue prefix + items text for partial/example markers.
            cue_window = text[m.start():m.start("items")]
            is_partial = bool(_PARTIAL_LIST_CUE.search(cue_window) or _PARTIAL_LIST_CUE.search(items_text))
            # Strip trailing non-list clauses like "and have it ready..." or "plus a blog if funded".
            trimmed_items = re.split(r"\b(?:with\s+|for\s+|ready\s+|due\s+|by\s+|in\s+total)\b", items_text, maxsplit=1)[0]
            # Remove leading partial cues before splitting.
            parts_source = trimmed_items
            item_spans: list[RuleSpan] = []
            cursor = 0
            # Split cleanly by separators while preserving exact offsets.
            tokens: list[tuple[int, int]] = []
            for sep in _ITEM_SPLIT.finditer(parts_source):
                tokens.append((cursor, sep.start()))
                cursor = sep.end()
            tokens.append((cursor, len(parts_source)))

            for rel_s, rel_e in tokens:
                seg = parts_source[rel_s:rel_e]
                # Remove leading partial words from a segment.
                stripped = re.sub(r"^(?:such\s+as|including|include|like|e\.g\.|for\s+example)\s+", "", seg.strip(), flags=re.I)
                if stripped.lower() != seg.strip().lower():
                    is_partial = True
                if not stripped or _NON_PAGE_ITEM.match(stripped):
                    if stripped:
                        is_partial = True
                    continue
                # Filter out obvious non-page phrases.
                if len(stripped.split()) > 4:
                    continue
                # Keep exact substring span inside items_text.
                lead_clean = re.sub(r"^(?:a|an|the)\s+", "", stripped, flags=re.I)
                final = re.sub(r"\s+page$", "", lead_clean, flags=re.I).strip(" \t\r\n-:;.,*")
                if not final or _NON_PAGE_ITEM.match(final):
                    continue
                if final[0].islower() and not is_partial and not re.match(r"^(?:home|about|contact|menu|gallery|pricing|faq|services?|team|blog|shop|portfolio|projects?|overview|studio|inquiries|work|news|careers|privacy|terms)$", final, re.I):
                    # Likely prose, not a page name list.
                    continue
                pos = parts_source.find(final, rel_s, rel_e)
                if pos < 0:
                    continue
                cs = items_start + pos
                ce = cs + len(final)
                item_spans.append(make_span(text, offsets, cs, ce))

            if len(item_spans) >= 2:
                # Tight full list span from first item start to last item end.
                full_span = make_span(text, offsets, item_spans[0].char_start, item_spans[-1].char_end)
                # Ensure list starts at least at items_start if trimmed matches cleanly.
                if full_span.char_start < items_start or full_span.char_end > items_end:
                    full_span = make_span(text, offsets, items_start, items_end)
                return full_span, item_spans, is_partial

    return None, [], False


def _extract_page_names(
    text: str,
    offsets: list[int],
    count_obs: RuleObservation,
    optional_spans: list[RuleSpan],
) -> RuleObservation:
    full_span, item_spans, is_partial = _extract_page_list(text, offsets)

    if count_obs.state == "conflict" or optional_spans:
        if full_span and optional_spans:
            return RuleObservation(
                "page_names",
                "conflict",
                None,
                _dedupe_spans([full_span, *optional_spans]),
                "Optional extra scope leaves the final page list unsettled.",
            )
        if full_span and count_obs.state == "conflict":
            return RuleObservation(
                "page_names",
                "conflict",
                None,
                _dedupe_spans([full_span, *count_obs.spans]),
                "Competing page counts leave the final page list unsettled.",
            )
        if optional_spans:
            return RuleObservation(
                "page_names",
                "conflict",
                None,
                _dedupe_spans(optional_spans),
                "Optional page scope leaves the final page list unsettled.",
            )
        return RuleObservation(
            "page_names",
            "conflict",
            None,
            count_obs.spans,
            "Competing page counts leave the final page list unsettled.",
        )

    if not item_spans:
        return RuleObservation("page_names", "abstain", None, (), "No explicit page list found.")

    if is_partial:
        return RuleObservation(
            "page_names",
            "partial",
            None,
            _dedupe_spans(item_spans),
            "Only example or partial page names were provided.",
        )

    unique_names: list[str] = []
    seen_cf: set[str] = set()
    unique_spans: list[RuleSpan] = []
    for sp in item_spans:
        cf = sp.quote.strip().casefold()
        if cf not in seen_cf:
            seen_cf.add(cf)
            unique_names.append(sp.quote.strip())
            unique_spans.append(sp)

    if count_obs.state == "verified" and count_obs.value is not None:
        expected = int(count_obs.value)
        if len(unique_names) == expected:
            return RuleObservation(
                "page_names",
                "verified",
                ", ".join(unique_names),
                tuple(unique_spans),
                "Complete page list matches the stated page count.",
            )
        if len(unique_names) < expected:
            return RuleObservation(
                "page_names",
                "partial",
                None,
                tuple(unique_spans),
                "Listed page names are fewer than the stated page count.",
            )
        return RuleObservation(
            "page_names",
            "conflict",
            None,
            tuple(unique_spans),
            "Listed page names exceed the stated page count.",
        )

    return RuleObservation(
        "page_names",
        "partial",
        None,
        tuple(unique_spans),
        "Page names listed without a confirmed matching count.",
    )


def _normalize_logo_actor(raw: str) -> str:
    actor = raw.strip(" \t\r\n.,;:")
    low = actor.lower()
    if re.match(r"^(?:i|we)(?:['’](?:ll|m|re)|\s+(?:will|am|are|can))", low) or low in {"i", "we", "me", "us", "the client", "client"}:
        return "Client"
    m_poss = re.match(r"^(?:our|my)\s+(.+)$", actor, re.I)
    if m_poss:
        return f"Client's {m_poss.group(1).strip()}"
    m_the = re.match(r"^the\s+(.+)$", actor, re.I)
    if m_the:
        role = m_the.group(1).strip()
        return role[0].upper() + role[1:]
    return actor[0].upper() + actor[1:] if actor else "Client"


def _extract_logo_provider(text: str, offsets: list[int]) -> RuleObservation:
    verified_hits: list[tuple[str, RuleSpan]] = []
    partial_hits: list[RuleSpan] = []

    for m in _LOGO_NEG_CLAUSE.finditer(text):
        partial_hits.append(make_span(text, offsets, m.start(), m.end()))

    for m in _LOGO_COND_CLAUSE.finditer(text):
        cs, ce = m.start(), m.end()
        if any(_overlaps((cs, ce), (s.char_start, s.char_end)) for s in partial_hits):
            continue
        partial_hits.append(make_span(text, offsets, cs, ce))

    for m in _LOGO_ACTIVE_FIRST.finditer(text):
        c_start, c_end = _subclause_bounds(text, m.start(), m.end())
        clause = text[c_start:c_end]
        if _LOGO_NEGATION.search(text[max(c_start, m.start() - 20):m.end()]):
            partial_hits.append(make_span(text, offsets, m.start(), m.end()))
            continue
        if _LOGO_CONDITIONAL.search(clause):
            partial_hits.append(make_span(text, offsets, m.start(), m.end()))
            continue
        if any(_overlaps((m.start(), m.end()), (s.char_start, s.char_end)) for s in partial_hits):
            continue
        verified_hits.append(("Client", make_span(text, offsets, m.start(), m.end())))

    for m in _LOGO_ACTIVE_ROLE.finditer(text):
        if any(_overlaps((m.start(), m.end()), (s.char_start, s.char_end)) for _, s in verified_hits):
            continue
        actor_raw = m.group("actor").strip()
        # Reject pronouns/indefinites/verbs.
        if re.match(r"^(?:they|he|she|it|who|someone|anyone|somebody|nobody|everybody|perhaps|maybe|actually)\b", actor_raw, re.I):
            continue
        c_start, c_end = _subclause_bounds(text, m.start(), m.end())
        clause = text[c_start:c_end]
        if _LOGO_NEGATION.search(text[max(c_start, m.start() - 20):m.end()]):
            partial_hits.append(make_span(text, offsets, m.start(), m.end()))
            continue
        if _LOGO_CONDITIONAL.search(clause):
            partial_hits.append(make_span(text, offsets, m.start(), m.end()))
            continue
        if any(_overlaps((m.start(), m.end()), (s.char_start, s.char_end)) for s in partial_hits):
            continue
        verified_hits.append((_normalize_logo_actor(actor_raw), make_span(text, offsets, m.start(), m.end())))

    for m in _LOGO_PASSIVE.finditer(text):
        if any(_overlaps((m.start(), m.end()), (s.char_start, s.char_end)) for _, s in verified_hits):
            continue
        c_start, c_end = _subclause_bounds(text, m.start(), m.end())
        clause = text[c_start:c_end]
        if _LOGO_NEGATION.search(text[max(c_start, m.start() - 20):m.end()]) or _LOGO_CONDITIONAL.search(clause):
            partial_hits.append(make_span(text, offsets, m.start(), m.end()))
            continue
        verified_hits.append((_normalize_logo_actor(m.group("actor")), make_span(text, offsets, m.start(), m.end())))

    if not verified_hits and not partial_hits:
        for m in _LOGO_POSSESS_ONLY.finditer(text):
            # Possession alone cannot establish who will supply the logo.
            if not _LOGO_DESIGN_REQUEST.search(text[m.start():m.end()]):
                partial_hits.append(make_span(text, offsets, m.start(), m.end()))

    if verified_hits and partial_hits:
        spans = _dedupe_spans([s for _, s in verified_hits] + partial_hits)
        return RuleObservation("logo_provider", "conflict", None, spans, "Conflicting or conditional logo ownership statements.")

    if verified_hits:
        actors = {actor.casefold(): actor for actor, _ in verified_hits}
        if len(actors) > 1:
            return RuleObservation(
                "logo_provider",
                "conflict",
                None,
                _dedupe_spans([s for _, s in verified_hits]),
                "Multiple competing logo providers stated.",
            )
        actor, span = verified_hits[0]
        return RuleObservation("logo_provider", "verified", actor, (span,), "Explicit logo supplier identified.")

    if partial_hits:
        return RuleObservation(
            "logo_provider",
            "partial",
            None,
            _dedupe_spans(partial_hits),
            "Logo mention is negated, conditional, or does not assign a supplier.",
        )

    return RuleObservation("logo_provider", "abstain", None, (), "No explicit logo provider rule match.")


def _extract_first_draft(text: str, offsets: list[int]) -> RuleObservation:
    verified: list[tuple[str, RuleSpan]] = []
    partial: list[RuleSpan] = []
    covered: list[tuple[int, int]] = []

    for pat in (_DRAFT_DATE_FORWARD, _DRAFT_DATE_REVERSE):
        for m in pat.finditer(text):
            if any(_overlaps((m.start(), m.end()), iv) for iv in covered):
                continue
            covered.append((m.start(), m.end()))
            date_val = m.group("date").strip()
            c_start, c_end = _subclause_bounds(text, m.start(), m.end())
            clause = text[c_start:c_end]
            prefix = text[max(c_start, m.start() - 35):m.start()]
            # Skip explicitly superseded historical dates.
            if _SUPERSESSION_CUE.search(prefix) and not re.search(r"\bnow\b", prefix, re.I):
                continue
            span = make_span(text, offsets, m.start(), m.end())
            # Strip the matched date text so month name "May" is never treated as modal "may".
            check_window = text[max(c_start, m.start() - 25):m.start("date")] + text[m.end("date"):m.end()]
            clause_no_date = text[c_start:m.start("date")] + text[m.end("date"):c_end]
            if _DATE_NEG_OR_TENTATIVE.search(check_window):
                partial.append(span)
            elif re.search(r"\b(?:if|unless|tentative|maybe|might|could|possibly|perhaps)\b", clause_no_date, re.I):
                partial.append(span)
            else:
                verified.append((date_val, span))

    if len({d.casefold() for d, _ in verified}) > 1:
        return RuleObservation(
            "first_draft",
            "conflict",
            None,
            _dedupe_spans([s for _, s in verified]),
            "Competing first-draft dates stated.",
        )

    if verified and partial:
        return RuleObservation(
            "first_draft",
            "conflict",
            None,
            _dedupe_spans([s for _, s in verified] + partial),
            "Conflicting or tentative first-draft dates stated.",
        )

    if verified:
        date_val, span = verified[0]
        return RuleObservation("first_draft", "verified", date_val, (span,), "Explicit first-draft milestone linked to a concrete date.")

    if partial:
        return RuleObservation("first_draft", "partial", None, _dedupe_spans(partial), "First-draft date is negated or tentative.")

    # Look for bare unassigned dates (never treat launch/go-live/final delivery as first draft).
    bare_spans: list[RuleSpan] = []
    for m in _BARE_DATE.finditer(text):
        c_start, c_end = _subclause_bounds(text, m.start(), m.end())
        # Narrow around coordinating conjunctions inside the same sentence if present.
        seg_left = max(
            text.rfind(",", 0, m.start()),
            text.rfind(" and ", 0, m.start()),
            c_start - 1,
        )
        local_before = text[max(c_start, seg_left):m.start()]
        local_clause = text[max(c_start, seg_left):min(c_end, m.end() + 30)]
        if _LAUNCH_CUE.search(local_before) or _LAUNCH_CUE.search(local_clause):
            # Launch/go-live/final delivery date — distinct from first draft; abstain!
            continue
        bare_spans.append(make_span(text, offsets, m.start(), m.end()))

    if bare_spans:
        return RuleObservation("first_draft", "partial", None, _dedupe_spans(bare_spans), "Date is not explicitly linked to the first-draft milestone.")

    return RuleObservation("first_draft", "abstain", None, (), "No explicit first-draft milestone date found.")


def has_design_cue(text: str) -> bool:
    return bool(_GENERIC_STYLE_PHRASE.search(text) or _PENDING_REF.search(text)
                or _CONCRETE_DESIGN_CUE.search(text))


def design_directive(text: str, quotes: list[str]) -> str | None:
    """Only recover a quoted, standalone color instruction with no competing cues."""
    match = re.search(
        r"(?:^|[.!?;]\s+)(use #[0-9a-f]{6} for (headings|buttons|links|body text|the background))(?=[.!;]|$)",
        text, re.I,
    )
    if not match or not any(match[1] in q for q in quotes):
        return None
    rest = text[:match.start(1)] + text[match.end(1):]
    if has_design_cue(rest) or match[2].removeprefix("the ").lower() in rest.lower():
        return None
    return match[1]


def _extract_design(text: str, offsets: list[int]) -> RuleObservation:
    # Rules never verify design; only surface clearly partial vague/pending signals.
    pending = [make_span(text, offsets, m.start(), m.end()) for m in _PENDING_REF.finditer(text)]
    if pending:
        return RuleObservation("design", "partial", None, _dedupe_spans(pending), "Design relies on pending or future references.")

    # If concrete design cues exist, abstain so the model reviews them in full context.
    if _CONCRETE_DESIGN_CUE.search(text):
        return RuleObservation("design", "abstain", None, (), "Concrete design details require contextual review.")

    style_spans: list[RuleSpan] = []
    for m in _GENERIC_STYLE_PHRASE.finditer(text):
        # Avoid matching non-design phrases like "simple site structure" unless styled.
        style_spans.append(make_span(text, offsets, m.start(), m.end()))
    if style_spans:
        return RuleObservation("design", "partial", None, _dedupe_spans(style_spans[:2]), "Only generic style adjectives were stated.")

    return RuleObservation("design", "abstain", None, (), "No design cues matched; requires contextual review.")


def extract_website(text: str) -> dict[str, RuleObservation]:
    """Run all deterministic website extractors and return the six keyed observations."""
    offsets = utf16_offsets(text)
    count_obs, optional_spans = _extract_page_count(text, offsets)
    names_obs = _extract_page_names(text, offsets, count_obs, optional_spans)
    design_obs = _extract_design(text, offsets)
    logo_obs = _extract_logo_provider(text, offsets)
    draft_obs = _extract_first_draft(text, offsets)
    approval_obs = RuleObservation("approval", "abstain", None, (), "Approval requires contextual review.")
    return {
        "page_count": count_obs,
        "page_names": names_obs,
        "design": design_obs,
        "logo_provider": logo_obs,
        "first_draft": draft_obs,
        "approval": approval_obs,
    }
