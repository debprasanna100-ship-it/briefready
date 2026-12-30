import type { Finding } from './api'

export const sample = "Make a modern five-page website by January 20. I'll provide the logo."

function evidence(quote: string) {
  const start = sample.indexOf(quote)
  return [{ start, end: start + quote.length, quote }]
}

// Local design fixture only. Never associate these findings with a different message.
export const findings: Omit<Finding, 'value'>[] = [
  { id: 'page_count', label: 'Page count', status: 'confirmed',
    reason: 'Client explicitly requested five pages.', evidence: evidence('five-page website') },
  { id: 'logo_provider', label: 'Logo provider', status: 'confirmed',
    reason: 'Client will supply the brand logo.', evidence: evidence("I'll provide the logo") },
  { id: 'design', label: 'Visual expectations', status: 'unclear',
    reason: 'Subjective aesthetic with no reference examples.', evidence: evidence('modern') },
  { id: 'first_draft', label: 'First-draft milestone', status: 'unclear',
    reason: 'The date could refer to the first draft, review, or launch.', evidence: evidence('by January 20') },
  { id: 'page_names', label: 'Exact page names', status: 'missing',
    reason: 'Which five pages should be included in the navigation?', evidence: [] },
  { id: 'approval', label: 'Approver & acceptance criteria', status: 'missing',
    reason: 'Who has final sign-off, and what defines an accepted deliverable?', evidence: [] },
]
