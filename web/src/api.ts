export type Project = 'website' | 'general'
export type Mode = Project | 'auto'
export const statuses = ['confirmed', 'unclear', 'missing'] as const
export type Status = typeof statuses[number]
export const decisions = ['page_count', 'page_names', 'design', 'logo_provider', 'first_draft', 'approval']

export type Finding = {
  id: string
  label: string
  status: Status
  value: string | null
  reason: string
  evidence: { start: number; end: number; quote: string }[]
}

export type Analysis = {
  detected_type: Project
  effective_type: Project
  findings: Finding[]
  questions: { text: string; finding_ids: string[]; priority: 'high' | 'medium' | 'low' }[]
  readiness: { confirmed: number; total: number; percent: number } | null
  draft: { brief: string; checklist: { id: string; text: string; checked: boolean }[] }
}

const errors: Record<number, string> = {
  422: 'Check your request and project type.',
  429: 'Analysis is busy. Please try again shortly. Your request and edits are still here.',
  502: 'The analysis could not be verified. Please retry.',
  503: 'Analysis is unavailable. Please try again later.',
  504: 'Analysis timed out. Please retry.',
}

function matchesRequest(result: Analysis, text: string, mode: Mode) {
  const project = mode === 'auto' ? result.detected_type : mode
  const score = result.readiness
  return ['website', 'general'].includes(result.detected_type) &&
    result.effective_type === project &&
    Array.isArray(result.findings) && result.findings.length > 0 &&
    result.findings.every(f => statuses.includes(f.status) && typeof f.label === 'string' &&
      typeof f.reason === 'string' && Array.isArray(f.evidence) &&
      (f.status === 'missing') === (f.evidence.length === 0) &&
      f.evidence.every(e => e.start >= 0 && e.end <= text.length && e.start < e.end &&
        text.slice(e.start, e.end) === e.quote)) &&
    Array.isArray(result.questions) && result.questions.every(q =>
      typeof q.text === 'string' && Array.isArray(q.finding_ids)) &&
    typeof result.draft?.brief === 'string' && Array.isArray(result.draft.checklist) &&
    result.draft.checklist.every(t => typeof t.text === 'string' && typeof t.checked === 'boolean') &&
    (project === 'general' ? score === null : score?.total === 6 &&
      Number.isInteger(score.confirmed) && Number.isFinite(score.percent) &&
      decisions.every(id => result.findings.filter(f => f.id === id).length === 1))
}

export async function analyzeRequest(text: string, mode: Mode, signal: AbortSignal): Promise<Analysis> {
  const response = await fetch('/api/analyze', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, mode }), signal: AbortSignal.any([signal, AbortSignal.timeout(35000)]),
  })
  const result = await response.json().catch(() => null)
  if (!response.ok) {
    if (response.status === 422 && result?.code === 'provider_size') {
      throw new Error('The full request exceeds current capacity. Please shorten it. Your edits are still here.')
    }
    const delay = result?.retry_after_seconds
    const unverified = response.status === 502 && result?.code === 'invalid_analysis'
    if ((response.status === 429 || unverified) && Number.isInteger(delay) && delay > 0) {
      const when = delay <= 120 ? 'in ' + delay + ' seconds' :
        'after ' + new Date(Date.now() + delay * 1000).toLocaleString()
      const explanation = unverified ? 'The analysis could not be verified. ' : ''
      throw new Error(explanation + 'Please try again ' + when + '. Your request and edits are still here.')
    }
    throw new Error(errors[response.status] || 'The server could not analyze this request.')
  }
  if (!result || !matchesRequest(result, text, mode)) throw new Error(errors[502])
  return result
}
