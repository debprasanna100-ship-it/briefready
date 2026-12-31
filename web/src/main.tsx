import { useRef, useState, useSyncExternalStore } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter'
import '@fontsource-variable/plus-jakarta-sans'
import './style.css'
import { sample } from './sample'
import { analyzeRequest, type Analysis, type Mode, type Project } from './api'
import { Badge, Workspace } from './Workspace'

function Example({ project }: { project: Project }) {
  return <aside className="example" aria-label="Example transformation">
    <div className="row small">
      <span>Example: From messy to ready</span>
      {project === 'website' && <span>Website readiness: Not yet analyzed</span>}
    </div>
    <div className="illustration">
      <div className="steps small">
        <span>Scattered<span className="desktop"> notes</span></span><span>Verified</span><span>Ready brief</span>
      </div>
      <div className="layers">
        <div className="message">
          <div className="row small">Mock café request <span className="tag">Raw message</span></div>
          <div className="source-text">“Hey, we need a <mark className="unclear">five-page website</mark>… <mark className="unclear">maybe six pages</mark>.
            Please <mark className="unclear">follow the style of the reference websites</mark>… <mark className="confirmed">Our designer will supply the logo</mark>.
            We need the <mark className="confirmed">first draft by February 10</mark>…”</div>
        </div>
      </div>
      <svg className="arrow" width="112" height="32" viewBox="0 0 112 32" aria-hidden="true">
        <path fill="#c4b5fd" d="M4 3l12 3-4 7-12-4zm18 6 13-3-3 10-14 1z"/>
        <path fill="#6366f1" d="M42 5l16 4-6 10-14-6zM66 11l15 4-5 9-15-4z"/>
        <path fill="#14b8a6" d="M87 12l11 8-13 7z"/><path fill="#4f46e5" d="M98 20l11 6-13 4z"/>
      </svg>
      <div className="sheet folded">
        <div className="row sheet-title"><img src="/favicon.svg" width="16" alt="" />Example organized brief<span className="tag">Mock example</span></div>
        <div className="row">Logo, Feb 10 draft, approver <Badge status="confirmed" count={3} /></div>
        <div className="row">Page count, final pages, style <Badge status="unclear" count={3} /></div>
        <div className="row">Missing decisions <Badge status="missing" count={0} /></div>
      </div>
    </div>
    <p><strong>Great projects begin with better questions.</strong> Your own brief, readiness score, and follow-up questions appear once you analyze a request.</p>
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

  const typeControl = <label className="type">
    <span className="desktop">Project type</span>
      <select aria-label="Project type" value={pending ?? mode} onChange={e => {
        const next = e.target.value as Mode
        if (review) void analyze(next)
        else { resetRequest(); setMode(next) }
      }}>
        <option value="auto">{review ? (review.detected_type === 'website' ? 'Website' : 'General') + ' (Detected)' : 'Auto-detect'}</option>
        <option value="website">Website</option>
        <option value="general">General</option>
      </select>
    </label>

  return <>
    <header>
      <div className="wrap row top">
        <div className="brand"><img src={review && compact ? "/favicon.svg" : "/logo.svg"} width={review && compact ? 20 : 28} height="24" alt="" />
          <span className={review ? 'desktop' : ''}>BriefReady</span>
          {review && <h1>{project === 'general' ? 'Project Brief' :
            (pageCount ? pageCount + '-Page ' : '') + 'Website Brief'}</h1>}
        </div>
        <div className="actions">
          {(!compact || !review) && typeControl}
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
    {review ? <Workspace typeControl={compact && typeControl} result={review} text={text} notice={notice} /> :
      <main className="wrap">
        <div className="intro">
          <h1>Less guessing. <span>More building.</span></h1>
          <p>Turn scattered client conversations into clear, evidence-backed project briefs.</p>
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
            {text === sample && <span className="tag">Mock request</span>}
            <textarea ref={input} id="request" rows={8} value={text} onChange={e => edit(e.target.value)}
              placeholder={compact ? 'Paste an email, Slack message, or call notes…'
              : "Paste the client's email, message, or call notes here…\n\nFor example: “Hey, we need a five-page website for our new café: Home, Menu, About, Gallery and Contact. Actually, we might also need an online ordering page, so maybe six pages…”"} />
            {notice}
            <div className="row submit">
              <div><div className="small desktop">{count} / 10,000 characters</div>
                <p>Your text goes to the configured AI provider, xKiro or Groq. Remove sensitive details first.</p></div>
              <button className="primary" disabled={!!pending} onClick={() => analyze(mode)}>Analyze Request <span aria-hidden="true">→</span></button>
            </div>
          </section>
          <Example project={project} />
        </div>
      </main>}
  </>
}

createRoot(document.getElementById('root')!).render(<App />)
