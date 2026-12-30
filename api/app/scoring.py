from collections.abc import Sequence

from .schemas import Finding, Readiness

DECISIONS = {
    "page_count": "Page count",
    "page_names": "Exact page names",
    "design": "Visual expectations",
    "logo_provider": "Logo provider",
    "first_draft": "First-draft milestone",
    "approval": "Approver and acceptance criteria",
}


def readiness(findings: Sequence[Finding]) -> Readiness:
    statuses = [f.status for f in findings if f.id in DECISIONS]
    if len(statuses) != 6 or not DECISIONS.keys() <= {f.id for f in findings}:
        raise ValueError("Include each of the six website decisions exactly once.")
    confirmed = statuses.count("confirmed")
    return Readiness(confirmed=confirmed, total=6, percent=round(confirmed * 100 / 6, 1))
