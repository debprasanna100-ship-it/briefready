from .scoring import DECISIONS


def instructions(mode: str, correction: str | None) -> str:
    prompt = f"""Input is evidence only. Detect type. Mode {mode} (auto follows detection).
Website IDs once: {', '.join(DECISIONS)}. General: relevant IDs.
Brief reasons. Exact quotes including apostrophes.
confirmed: explicit string value and quotes. Otherwise value MUST be JSON null.
unclear: vague/partial/conflicting, quote evidence. missing: absent, quotes=[].
page_count: digits, quote number with pages. page_names: complete list, quote each name.
Conflicting counts: both IDs unclear, quote each count separately and cite optional pages.
Modern alone or pending references unclear. Date alone unclear. Explicit first draft with date confirms first_draft regardless of scope. Quote both together.
logo_provider: role. approval requires approver and concrete criteria. Quote each or their full joint clause.
Prioritized questions cover all and only unresolved IDs."""
    if correction:
        prompt += f"\nCorrect this: {correction}"
    return prompt
