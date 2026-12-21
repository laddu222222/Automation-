import React, { useState } from 'react'
import { Card, Chip, useData, fmtTs } from '../components.jsx'

const CATS = ['Channel Management', 'Content Research', 'Script Writing', 'Voice & Audio',
              'Video Production', 'Thumbnail & Branding', 'YouTube SEO', 'Publishing',
              'Growth & Analytics', 'Master Control']

export default function Agents() {
  const [cat, setCat] = useState('')
  const [view, setView] = useState('matrix')
  const { data: ag } = useData('/api/agents', { refresh: 30000 })
  const { data: runs } = useData('/api/agents/runs?limit=60', { enabled: view === 'runs', refresh: 30000 })

  const agents = (ag?.agents || []).filter((a) => !cat || a.category === cat)

  return (
    <div>
      <div className="page-title">AI Agents — fixed registry of exactly 50</div>
      <div className="page-sub">
        10 categories · every agent has a unique responsibility, inputs/outputs, tools, model tier,
        dependencies, retry policy and quality standard. New capabilities are assigned to existing agents —
        the count never changes.
      </div>
      <div className="toolbar">
        <select className="select-inline" value={cat} onChange={(e) => setCat(e.target.value)}>
          <option value="">All categories</option>
          {CATS.map((c) => <option key={c}>{c}</option>)}
        </select>
        <button className={`btn ${view === 'matrix' ? 'accent' : ''}`} onClick={() => setView('matrix')}>Matrix</button>
        <button className={`btn ${view === 'runs' ? 'accent' : ''}`} onClick={() => setView('runs')}>Recent runs</button>
        <div className="spacer" />
        <span className="muted">Total: <b>{ag?.count ?? '…'}</b> agents</span>
      </div>

      {view === 'matrix' && (
        <Card title={cat || 'All agents'}>
          <table>
            <thead><tr><th>#</th><th>Agent</th><th>Responsibility</th><th>Tools</th><th>Model</th><th>Depends</th><th>Retries</th><th>24h runs</th></tr></thead>
            <tbody>
              {agents.map((a) => (
                <tr key={a.id}>
                  <td className="mono">{a.id}</td>
                  <td><b>{a.name}</b><div className="muted" style={{ fontSize: 11 }}>{a.category}</div></td>
                  <td className="truncate" style={{ maxWidth: 340 }} title={a.responsibility}>{a.responsibility}</td>
                  <td className="muted" style={{ fontSize: 12 }}>{a.tools}</td>
                  <td><span className={`chip ${a.model === 'pro' ? 'purple' : 'blue'}`}>{a.model}</span></td>
                  <td className="mono muted">{a.depends_on.join(',') || '—'}</td>
                  <td>{a.retries}</td>
                  <td className="mono">
                    {a.runs_24h}
                    {a.failed_24h > 0 && <span style={{ color: 'var(--red)' }}> ({a.failed_24h}✗)</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}

      {view === 'runs' && (
        <Card title="Recent agent executions">
          <table>
            <thead><tr><th>Agent</th><th>Status</th><th>Model</th><th>Attempts</th><th>Finished</th><th>Output / error</th></tr></thead>
            <tbody>
              {(runs || []).map((r) => (
                <tr key={r.id}>
                  <td>{r.agent_id}. {r.agent_name}</td>
                  <td><Chip value={r.status} /></td>
                  <td className="mono muted">{r.model}</td>
                  <td>{r.attempts}</td>
                  <td className="muted">{fmtTs(r.finished_at)}</td>
                  <td className="truncate mono muted" style={{ maxWidth: 420 }}
                      title={r.error || r.output_summary || ''}>
                    {r.error || r.output_summary || '—'}
                  </td>
                </tr>
              ))}
              {runs && runs.length === 0 && <tr><td colSpan="6" className="empty">No agent runs recorded yet.</td></tr>}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  )
}
