import React, { useState } from 'react'
import { Card, Chip, useData, fmtTs } from '../components.jsx'
import { api } from '../api.js'

const FACTORS = ['audience_interest', 'search_demand', 'viewer_curiosity', 'niche_relevance',
                 'competition_opportunity', 'originality', 'production_feasibility']
const CAPS = { audience_interest: 25, search_demand: 20, viewer_curiosity: 15, niche_relevance: 15,
               competition_opportunity: 10, originality: 10, production_feasibility: 5 }

export default function Research({ notify }) {
  const [status, setStatus] = useState('')
  const [running, setRunning] = useState(false)
  const { data: topics, reload } = useData(`/api/topics?status=${status}`, { refresh: 30000 })

  const runResearch = async () => {
    setRunning(true)
    try {
      await api.post('/api/topics/run-research')
      notify('Research cycle queued — results appear here as agents finish')
      reload()
    } catch (e) { notify(String(e.message || e), true) }
    finally { setRunning(false) }
  }

  return (
    <div>
      <div className="page-title">Topic Intelligence</div>
      <div className="page-sub">
        Pipeline: Niche → Audience → Trends → Competitors → Keywords → Ideas → Validation (100 pts) → Plan.
        Scores ≥80 eligible · 70–79 reserve · &lt;70 rejected. Opportunity assessment, never a virality prediction.
      </div>
      <div className="toolbar">
        <select className="select-inline" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {['queued', 'reserve', 'rejected', 'producing', 'produced', 'published'].map((s) => <option key={s}>{s}</option>)}
        </select>
        <div className="spacer" />
        <button className="btn accent" onClick={runResearch} disabled={running}>
          {running ? 'Queuing…' : 'Run research now'}
        </button>
      </div>
      <Card title={`Topics (${topics?.length ?? '…'})`}>
        <table>
          <thead>
            <tr><th>Title</th><th>Score</th><th>Breakdown</th><th>Status</th><th>Confidence</th><th>Created</th></tr>
          </thead>
          <tbody>
            {(topics || []).map((t) => (
              <tr key={t.id}>
                <td>
                  <div className="truncate" style={{ maxWidth: 300 }}>{t.title}</div>
                  {t.angle && <div className="muted" style={{ fontSize: 12 }}>{t.angle}</div>}
                </td>
                <td>
                  <b style={{ color: t.total_score >= 80 ? 'var(--green)' : t.total_score >= 70 ? 'var(--accent)' : 'var(--red)' }}>
                    {t.total_score}
                  </b>
                  <div className="bar" style={{ width: 90 }}>
                    <div style={{ width: `${t.total_score}%`, background: t.total_score >= 80 ? 'var(--green)' : t.total_score >= 70 ? 'var(--accent)' : 'var(--red)' }} />
                  </div>
                </td>
                <td className="mono muted" style={{ fontSize: 11 }}>
                  {FACTORS.map((f) => `${f.slice(0, 4)}:${t.score_detail?.[f] ?? 0}/${CAPS[f]}`).join('  ')}
                </td>
                <td><Chip value={t.status === 'queued' ? 'eligible' : t.status} /></td>
                <td>{t.confidence != null ? Math.round(t.confidence * 100) + '%' : '—'}</td>
                <td className="muted">{fmtTs(t.created_at)}</td>
              </tr>
            ))}
            {topics && topics.length === 0 && (
              <tr><td colSpan="6" className="empty">No topics yet — run a research cycle (or wait for the 03:00 IST schedule).</td></tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  )
}
