from .schemas import ChecklistItem, Draft, ReviewedFinding


def build_draft(findings: list[ReviewedFinding], website: bool) -> Draft:
    lines = ["# Website project brief" if website else "# Project brief", ""]
    checklist = []
    for finding in findings:
        label = finding.label
        lines.append(f"- {label}: {finding.value or 'To be confirmed'}")
        task = f"Confirm {label}" if finding.value is None else f"Review {label}: {finding.value}"
        if website and finding.id == "logo_provider" and finding.value:
            task = f"Obtain logo from {finding.value}"
        checklist.append(ChecklistItem(id=finding.id, text=task, checked=False))
    if website and not any(f.id == "launch" for f in findings):
        lines.append("- Launch date: To be confirmed")
    return Draft(brief="\n".join(lines), checklist=checklist)
