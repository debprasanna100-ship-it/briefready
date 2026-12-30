import { useRef, useState, useSyncExternalStore } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter'
import '@fontsource-variable/plus-jakarta-sans'
import './style.css'
import { findings, sample } from './sample'
import { analyzeRequest, type Analysis, type Mode, type Project } from './api'
import { Badge, SourceText, Workspace } from './Workspace'

function Example({ project }: { project: Project }) {
  return <aside className="example" aria-label="Example transformation">
    <div className="row small">
      <span>Example: From messy to ready</span>
      {project === 'website' && <span>Website readiness: Not yet analyzed</span>}
    </div>
    <div className="illustration">
      <div className="message">
        <div className="small">Example client message <i /></div>
        <SourceText text={sample} items={findings} />
      </div>
      <svg className="arrow" width="64" height="36" viewBox="0 0 64 36" fill="none" aria-hidden="true">
        <path d="M12 4C26 5 35 13 33 29" stroke="#4338CA" strokeWidth="1.85" strokeLinecap="round" strokeDasharray="2.5 2.5"/>
        <path d="M27.5 24.5C30 27 32 29.5 33 31C34.5 29 37 26.5 39.5 24" stroke="#4338CA" strokeWidth="1.85" strokeLinecap="round"/>
        <circle cx="46" cy="14" r="3" fill="#14B8A6"/>
      </svg>
      <div className="sheet folded">
        <div className="row sheet-title"><strong><i />Example organized brief</strong><small>Example only</small></div>
        <div className="row">5 pages &amp; client provides logo <Badge status="confirmed" /></div>
        <div className="row">“Modern” style &amp; Jan 20 milestone <Badge status="unclear" /></div>
        <div className="row">Exact page names &amp; approver <Badge status="missing" /></div>
      </div>
    </div>
    <p className="desktop">Your own brief, readiness score, and follow-up questions appear after you analyze a request.</p>
  </aside>
}

const mobile = window.matchMedia('(max-width: 767px)')
function subscribe(update: () => void) {
  mobile.addEventListener('change', update)
  return () => mobile.removeEventListener('change', update)
}

function App() {
  const compact = useSyncExternalStore(subscribe, () => mobile.matches)
  const [text, setText] = useState('')
  const [review, setReview] = useState<Analysis | null>(null)
  const [mode, setMode] = useState<Mode>('auto')
  const [pending, setPending] = useState<Mode | null>(null)
  const [retry, setRetry] = useState<Mode | null>(null)
  const current = useRef<AbortController | null>(null)
  const cache = useRef(new Map<Mode, Analysis>())
  const [message, setMessage] = useState('')
  const input = useRef<HTMLTextAreaElement>(null)
  const project = review?.effective_type ?? (mode === 'auto' ? 'website' : mode)
  const count = Array.from(text).length
  const pageCount = review?.findings.find(f => f.id === 'page_count' && f.status === 'confirmed')?.value

  function resetRequest() {
    current.current?.abort()
    current.current = null
    setPending(null)
    setRetry(null)
    setMessage('')
  }

  function edit(value: string) {
    resetRequest()
    cache.current.clear()
    setText(value)
  }

  function fill(value: string) {
    edit(value)
    input.current?.focus()
  }

  async function paste() {
    try {
      const value = await navigator.clipboard.readText()
      if (value) fill(value)
      else setMessage('Your clipboard is empty.')
    } catch {
      input.current?.focus()
      setMessage('Paste directly into the client request field.')
    }
  }

  async function analyze(next: Mode) {
    if (!text.trim()) return setMessage('Enter a client request or choose Try Sample.')
    if (count > 10000) return setMessage('Shorten the request to 10,000 characters.')
    resetRequest()
    const controller = new AbortController()
    current.current = controller
    setPending(next)
    try {
      const result = cache.current.get(next) ?? await analyzeRequest(text, next, controller.signal)
      if (controller.signal.aborted) return
      cache.current.set(next, result)
      cache.current.set(result.effective_type, result)
      setReview(result)
      setMode(next)
      if (!review) window.scrollTo(0, 0)
    } catch (error) {
      if (controller.signal.aborted) return
      setRetry(next)
      setMessage(error instanceof TypeError ? 'Could not reach the analysis service.' :
        error instanceof Error ? error.message : 'Analysis failed. Please retry.')
    } finally {
      if (current.current === controller) {
        current.current = null
        setPending(null)
      }
    }
  }

  const notice = pending ? <p role="status" className="notice">
    {review ? 'Updating requirements… Your current review is still visible.' : 'Analyzing requirements and verifying source quotes…'}
    <button onClick={resetRequest}>Cancel</button>
  </p> : message && <p role="alert" className="notice">{message}
    {retry && <button onClick={() => analyze(retry)}>Retry</button>}
  </p>

  return <>
    <header>
      <div className="wrap row top">
        <div className="brand"><img src="/logo.svg" width="24" height="24" alt="" />
          <span className={review ? 'desktop' : ''}>BriefReady</span>
          {review && <strong>{project === 'general' ? 'Project Brief' :
            (pageCount ? pageCount + '-Page ' : '') + 'Website Brief'}</strong>}
        </div>
        <div className="actions">
          <label className="type"><span className="desktop">Project type</span>
            <select aria-label="Project type" value={pending ?? mode} onChange={e => {
              const next = e.target.value as Mode
              if (review) void analyze(next)
              else { resetRequest(); setMode(next) }
            }}>
              <option value="auto">{review ? (review.detected_type === 'website' ? 'Website' : 'General') + ' (Detected)' : 'Auto'}</option>
              <option value="website">Website</option>
              <option value="general">General</option>
            </select>
          </label>
          {review ? <button onClick={() => {
            if (window.confirm('Start a new brief? This clears your current draft and checklist.')) {
              setReview(null)
              setMode('auto')
              fill('')
              window.scrollTo(0, 0)
            }
          }}>New Brief</button> : <span className="desktop">No login required</span>}
        </div>
      </div>
    </header>
    {review ? <Workspace result={review} text={text} notice={notice} /> :
      <main className="wrap">
        <div className="intro">
          <h1>Get clarity <br className="mobile" />before you start.</h1>
          <p className="desktop">Turn messy client emails, Slack threads, or call notes into an organized brief with exact source highlights and clear follow-up questions.</p>
          <p className="mobile">Turn messy client messages into organized, evidence-backed briefs.</p>
        </div>
        <div className="new-grid">
          <section className="card editor">
            <div className="row controls">
              <h2><label htmlFor="request">Client request</label></h2>
              <span className="small mobile">{count} / 10,000</span>
              <div className="actions">
                <button onClick={paste}>Paste Request</button>
                <button onClick={() => fill(sample)}>Try Sample</button>
              </div>
            </div>
            <textarea ref={input} id="request" rows={8} value={text} onChange={e => edit(e.target.value)}
              placeholder={compact ? 'Paste an email, Slack message, or call notes…'
              : "Paste the client's email, message, or call notes here…\n\nFor example: “" + sample + "”"} />
            {notice}
            <div className="row submit">
              <div><div className="small desktop">{count} / 10,000 characters</div>
                <p>Groq analyzes your text. Google Gemini may receive it during temporary outages or rate limits.</p></div>
              <button className="primary" disabled={!!pending} onClick={() => analyze(mode)}>Analyze Request <span aria-hidden="true">→</span></button>
            </div>
          </section>
          <Example project={project} />
        </div>
      </main>}
  </>
}

createRoot(document.getElementById('root')!).render(<App />)
