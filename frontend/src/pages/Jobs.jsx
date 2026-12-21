import React, { useState } from 'react'
import { Card, Chip, useData, fmtTs } from '../components.jsx'
import { api } from '../api.js'

export default function Jobs({ notify }) {
  const [status, setStatus] = useState('')
  const { data: jobs, reload } = useData(`/api/jobs?status=${status}&limit=200`, { refresh: 8000 })

  const act = async (id, fn) => {
    try { await fn(); notify(`Job #id ${id} updated`); reload() } catch (e) { notify(String(e.message || e), true) }
  }

  return (
    <div>
      <div className="page-title">Task Queue</div>
      <div className="page-sub">
        Persistent SQLite queue — jobs survive restarts, retries use exponential backoff,
        dead jobs can be manually re-queued. Duplicate execution is prevented by dedupe keys.
      </div>
      <div className="toolbar">
        <select className="select-inline" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {['queued', 'running', 'done', 'dead', 'cancelled'].map((s) => <option key={s}>{s}</option>)}
        </select>
        <div className="spacer" />
        <button className="btn" onClick={reload}>Refresh</button>
      </div>
      <Card title={`Jobs (${jobs?.length ?? '…'})`}>
        <table>
          <thead><tr><th>ID</th><th>Type</th><th>Status</th><th>Attempts</th><th>Run after</th><th>Video</th><th>Last error</th><th></th></tr></thead>
          <tbody>
            {(jobs || []).map((j) => (
              <tr key={j.id}>
                <td className="mono">{j.id}</td>
                <td className="mono">{j.type}</td>
                <td><Chip value={j.status} /></td>
                <td>{j.attempts}/{j.max_attempts}</td>
                <td className="muted">{fmtTs(j.run_after)}</td>
                <td className="mono">{j.video_id || '—'}</td>
                <td className="truncate mono muted" style={{ maxWidth: 300 }} title={j.last_error || ''}>{j.last_error || '—'}</td>
                <td>
                  <div className="row">
                    {(j.status === 'dead' || j.status === 'cancelled') && (
                      <button className="btn small" onClick={() => act(j.id, () => api.post(`/api/jobs/${j.id}/retry`))}>Retry</button>
                    )}
                    {(j.status === 'queued' || j.status === 'running') && (
                      <button className="btn small" onClick={() => act(j.id, () => api.post(`/api/jobs/${j.id}/cancel`))}>Cancel</button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
            {jobs && jobs.length === 0 && <tr><td colSpan="8" className="empty">No jobs match this filter.</td></tr>}
          </tbody>
        </table>
      </Card>
    </div>
  )
}
