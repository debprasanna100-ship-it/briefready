import { useState, type ReactNode } from 'react'
import { decisions, statuses, type Analysis, type Finding, type Status } from './api'
import { sample } from './sample'

const labels = { confirmed: 'Confirmed', unclear: 'Unclear', missing: 'Missing' }

export function Badge({ status, count }: { status: Status; count?: number }) {
  return <span className={'badge ' + status}>
    <span aria-hidden="true">{{ confirmed: '✓', unclear: '◷', missing: '!' }[status]}</span>
    {labels[status]}{count !== undefined && ` · ${count}`}
  </span>
}

export function SourceText({ text, items, active, select }: {
  text: string; items: Omit<Finding, 'value'>[]; active?: string; select?: (id: string) => void
}) {
  const parts: ReactNode[] = []
  const spans = items.flatMap(item => item.evidence.map(span => ({ ...span, item })))
  // Split only at evidence boundaries. Cycle through shared matches without repeating text.
  const bounds = [...new Set([0, text.length, ...spans.flatMap(s => [s.start, s.end])])].sort((a,b) => a-b)
  const open = new Set<typeof spans[number]>()
  spans.sort((a,b) => a.start-b.start)
  let index = 0
  for (let i = 0; i < bounds.length - 1; i++) {
    const start = bounds[i], end = bounds[i + 1]
    for (const span of open) if (span.end <= start) open.delete(span)
    while (spans[index]?.start === start) open.add(spans[index++])
    const matches = [...new Set([...open].map(s => s.item))]
    const quote = text.slice(start, end)
    // Overlaps can leave punctuation between ranges. Keep it in the text flow.
    if (!matches.length || /^[\s\p{P}]+$/u.test(quote)) { parts.push(quote); continue }
    const selected = matches.findIndex(f => f.id === active)
    const item = matches[selected] ?? matches[0]
    const style = item.status + (active === item.id ? ' selected' : '')
    parts.push(select
      ? <button key={start} className={style} title={matches.map(f => f.label).join(', ')}
          onClick={() => select(matches[(selected + 1) % matches.length].id)}>{quote}</button>
      : <mark key={start} className={style}>{quote}</mark>)
  }
  return <div className="source-text">“{parts}”</div>
}

function Copy({ text, label }: { text: string; label: string }) {
  const [feedback, setFeedback] = useState('')
  return <button className="copy" aria-live="polite" onClick={async () => {
    try {
      await navigator.clipboard.writeText(text)
      setFeedback('Copied')
    } catch {
      setFeedback('Copy unavailable')
    }
    setTimeout(() => setFeedback(''), 1800)
  }}>{feedback || label}</button>
}

function Clarify({ result, expanded, toggle }: {
  result: Analysis; expanded: boolean; toggle: () => void
}) {
  const { questions, findings } = result
  return <section className="card clarify" id="clarify">
    <div className="row subhead">
      <h2><button aria-expanded={expanded} onClick={toggle}>What to clarify ({questions.length})</button></h2>
      {!!questions.length && <Copy label={'Copy all (' + questions.length + ')'} text={questions.map(q => q.text).join('\n')} />}
    </div>
    <div hidden={!expanded}>
    <p className="tip">Great projects begin with better questions.</p>
    {!questions.length && <p>No outstanding questions.</p>}
    {questions.map((q, index) => {
      const related = findings.filter(f => q.finding_ids.includes(f.id))
      const status = related[0]?.status ?? 'unclear'
      return <div key={index} className="row question">
        <div><strong className={status}>#{index + 1} · {q.priority} priority · {related.map(f => f.label).join(', ')}</strong><p>{q.text}</p></div>
        <Copy label="Copy" text={q.text} />
      </div>
    })}
    </div>
  </section>
}

function Brief({ initial }: { initial: Analysis['draft'] }) {
  const [edited, setEdited] = useState<string>()
  const [changes, setChanges] = useState<Analysis['draft']['checklist']>()
  const draft = edited ?? initial.brief
  const tasks = changes ?? initial.checklist
  const markdown = draft + '\n\n## Checklist\n' + tasks.map(task =>
    '- [' + (task.checked ? 'x' : ' ') + '] ' + task.text).join('\n')
  return <section id="brief" className="brief">
    <h2 className="mobile">Brief &amp; checklist</h2>
    <p className="desktop">Your edits are preserved when switching project type.</p>
    <label className="desktop" htmlFor="draft">Editable project brief</label>
    <textarea id="draft" aria-label="Editable project brief" rows={10} value={draft} onChange={e => setEdited(e.target.value)} />
    <h3>Deliverables &amp; pre-kickoff checklist</h3>
    {tasks.map(task => <label key={task.id}><input type="checkbox" checked={task.checked}
      onChange={() => setChanges(tasks.map(t => t.id === task.id ? { ...t, checked: !t.checked } : t))} />{task.text}</label>)}
    <div className="actions">
      <Copy label="Copy Brief" text={draft} />
      <a download="briefready.md" href={'data:text/markdown;charset=utf-8,' + encodeURIComponent(markdown)}>Download Markdown</a>
    </div>
  </section>
}

export function Workspace({ result, text, notice, typeControl }: { typeControl: ReactNode; result: Analysis; text: string; notice: ReactNode }) {
  const [active, setActive] = useState('')
  const [showQuestions, setShowQuestions] = useState(true)
  const [collapsed, setCollapsed] = useState<Status[]>([])
  const [tab, setTab] = useState('known')
  const [section, setSection] = useState('source')
  const { findings, readiness } = result
  const scored = statuses.flatMap(s => findings.filter(f => decisions.includes(f.id) && f.status === s))
  function select(id: string, target: string) {
    setTab('known')
    setActive(id)
    if (target === 'clarify') setShowQuestions(true)
    const status = findings.find(f => f.id === id)?.status
    setCollapsed(previous => previous.filter(s => s !== status))
    setSection(target.startsWith('finding-') ? 'known' : target)
    requestAnimationFrame(() => document.getElementById(target)?.scrollIntoView({ block: 'nearest' }))
  }
  return <>
    <div className="meter">
      <div className="wrap summary">
        {typeControl}
        {readiness ? <>
          <strong className="desktop">Website Project Readiness</strong>
          <strong className="score">{readiness.confirmed}/{readiness.total} <span className="sr">confirmed</span> ({readiness.percent}%)</strong>
          <div className="segments" aria-label={statuses.map(s => scored.filter(f => f.status === s).length + ' ' + s).join(', ')} role="img">
            {scored.map(f => <span key={f.id} className={f.status} />)}
          </div>
          <div className="counts">{statuses.map(status =>
            <strong className={status} key={status}>{scored.filter(f => f.status === status).length} {labels[status]}</strong>)}</div>
          <span className="explain">Decision completion, not AI confidence.</span>
        </> : <strong>General review</strong>}
      </div>
    </div>
    {notice && <div className="wrap">{notice}</div>}
    <nav className="mobile">
      {Object.entries({ source: 'Client request', known: 'What we know', clarify: 'Clarify', brief: 'Brief' }).map(([id, label]) =>
        <a key={id} href={'#' + id} aria-current={section === id ? 'location' : undefined} className={section === id ? 'current' : ''} onClick={() => {
          setSection(id)
          if (id === 'clarify') setShowQuestions(true)
        }}>{label}</a>)}
    </nav>
    <main className="wrap workspace">
      <div className="left">
        <section className="card source" id="source">
          <div className="row"><h2>Client request {text === sample && <span className="tag">Mock input</span>}</h2><span className="small">{Array.from(text).length} / 10,000<span className="desktop"> characters</span></span></div>
          <SourceText text={text} items={findings} active={active} select={id => select(id, 'finding-' + id)} />
          <p className="desktop">Select an underlined phrase or finding to highlight matching source evidence.</p>
        </section>
        <Clarify result={result} expanded={showQuestions} toggle={() => setShowQuestions(!showQuestions)} />
      </div>
      <div className={'results card show-' + tab}>
        <div className="tabs desktop">
          <button aria-pressed={tab === 'known'} onClick={() => setTab('known')}>What we know ({findings.length})</button>
          <button aria-pressed={tab === 'brief'} onClick={() => setTab('brief')}>Brief &amp; checklist</button>
        </div>
        <section id="known" className="folded">
          <h2 className="mobile">What we know ({findings.length})</h2>
          {statuses.map(status => {
            const group = findings.filter(f => f.status === status)
            const expanded = group.length > 0 && !collapsed.includes(status)
            return <div className="group" key={status}>
              <h3><button disabled={!group.length} aria-expanded={expanded} onClick={() => setCollapsed(expanded
                ? [...collapsed, status] : collapsed.filter(s => s !== status))}>
                {{ confirmed: 'Confirmed', unclear: 'Unclear or ambiguous', missing: 'Missing evidence' }[status]}
                <span className={status}>{group.length} of {findings.length}</span>
              </button></h3>
              <div className="entries" hidden={!expanded}>
              {group.map(f => <button key={f.id} id={'finding-' + f.id}
                className={'finding ' + status + (active === f.id ? ' selected' : '')}
                onClick={() => select(f.id, f.evidence.length ? 'source' : 'clarify')}>
                <span className="row">{f.label}<Badge status={status} /></span>
                {f.evidence.length ? <>{f.reason}
                  <span className="quotes">{[...new Set(f.evidence.map(e => e.quote))].map(quote =>
                    <b key={quote}>“{quote}”</b>)}</span></>
                  : <><b>No source evidence</b> — {f.reason}</>}
              </button>)}
              </div>
            </div>
          })}
        </section>
        <Brief initial={result.draft} />
      </div>
    </main>
  </>
}
