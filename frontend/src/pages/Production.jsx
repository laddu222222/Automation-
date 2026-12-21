import React, { useState } from 'react'
import { Card, Chip, useData, fmtTs, fmtDur } from '../components.jsx'
import { api } from '../api.js'

function Detail({ id, onClose, notify }) {
  const { data: v, reload } = useData(`/api/videos/${id}`)
  if (!v) return <Card title={`Video #${id}`}><div className="empty"><span className="spin" /></div></Card>
  const meta = v.metadata || {}
  const qc = v.qc_report || {}
  const script = v.script
  const act = async (fn, msg) => {
    try { await fn(); notify(msg); reload() } catch (e) { notify(String(e.message || e), true) }
  }
  return (
    <Card title={`Video #${v.id} · ${v.kind}`} right={<button className="btn small" onClick={onClose}>Close</button>}>
      <div className="row" style={{ marginBottom: 10 }}>
        <Chip value={v.status} /> <Chip value={v.stage} />
        {v.approved ? <Chip value="approved" /> : <Chip value="pending" />}
        <span className="muted">{fmtDur(v.duration_seconds)}</span>
        {v.youtube_id && <a href={`https://youtu.be/${v.youtube_id}`} target="_blank" rel="noreferrer">youtu.be/{v.youtube_id}</a>}
      </div>
      <div className="detail-box" style={{ marginBottom: 10 }}>{v.title}</div>
      {meta.description && (
        <><h3>Description</h3><div className="detail-box" style={{ marginBottom: 10 }}>{meta.description}</div></>
      )}
      {meta.tags?.length > 0 && <div className="row" style={{ marginBottom: 10 }}>
        {meta.tags.slice(0, 12).map((t) => <span key={t} className="chip gray">{t}</span>)}
      </div>}
      <h3>QC report</h3>
      <div className="detail-box" style={{ marginBottom: 10 }}>
        {qc.pass !== undefined ? `pass: ${qc.pass}\n` : ''}
        {qc.issues?.length ? `issues: ${qc.issues.join('; ')}\n` : ''}
        {qc.measurements ? JSON.stringify(qc.measurements, null, 2) : 'no measurements'}
      </div>
      {v.checks?.length > 0 && <>
        <h3>Policy checks</h3>
        <table><tbody>
          {v.checks.map((c, i) => (
            <tr key={i}><td>{c.check_name}</td><td><Chip value={c.result} /></td>
              <td className="mono muted truncate">{JSON.stringify(c.details)}</td></tr>
          ))}
        </tbody></table>
      </>}
      {script?.segments?.length > 0 && <>
        <h3 style={{ marginTop: 12 }}>Script ({script.segments.length} lines, est. {script.estimated_seconds}s)</h3>
        <div className="detail-box">
          {script.segments.slice(0, 40).map((s, i) => (
            <div key={i}><b style={{ color: s.speaker === 'male' ? 'var(--blue)' : 'var(--pink,#ff8cbe)' }}>
              {s.speaker === 'male' ? 'HOST' : 'GUEST'}:</b> {s.text}</div>
          ))}
        </div>
      </>}
      {v.shorts?.length > 0 && <>
        <h3 style={{ marginTop: 12 }}>Shorts from this video</h3>
        <table><thead><tr><th>#</th><th>Title</th><th>Status</th><th>Length</th><th>Scheduled</th></tr></thead>
          <tbody>{v.shorts.map((s) => (
            <tr key={s.id}><td>{s.id}</td><td className="truncate">{s.title}</td>
              <td><Chip value={s.status} /></td><td>{fmtDur(s.duration_seconds)}</td>
              <td className="muted">{fmtTs(s.scheduled_at)}</td></tr>
          ))}</tbody></table>
      </>}
      <div className="row" style={{ marginTop: 14 }}>
        <button className="btn" onClick={() => act(() => api.post(`/api/videos/${v.id}/approve`), 'Video approved')}>Approve</button>
        <button className="btn" onClick={() => act(() => api.post(`/api/videos/${v.id}/publish-now`), 'Queued for immediate publish')}>Publish now</button>
        <button className="btn" onClick={() => act(() => api.post(`/api/videos/${v.id}/retry`), 'Re-queued at failed stage')}>Retry failed stage</button>
      </div>
      {v.error && <div className="error" style={{ marginTop: 8 }}>Last error: {v.error}</div>}
    </Card>
  )
}

export default function Production({ notify }) {
  const [kind, setKind] = useState('')
  const [status, setStatus] = useState('')
  const [openId, setOpenId] = useState(null)
  const { data: vids, reload } = useData(`/api/videos?kind=${kind}&status=${status}`, { refresh: 10000 })

  return (
    <div>
      <div className="page-title">Production</div>
      <div className="page-sub">Long-form pipeline & Shorts queue — statuses: Pending → Researching → Script Ready → Producing → Rendering → Quality Check → Ready to Publish → Publishing → Published</div>
      <div className="toolbar">
        <select className="select-inline" value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="">All kinds</option><option value="longform">Long-form</option><option value="short">Shorts</option>
        </select>
        <select className="select-inline" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {['pending', 'researching', 'script_ready', 'producing', 'rendering', 'quality_check',
            'ready_to_publish', 'publishing', 'published', 'failed'].map((s) => <option key={s}>{s}</option>)}
        </select>
        <div className="spacer" />
        <button className="btn" onClick={reload}>Refresh</button>
      </div>
      <div className="grid c2" style={{ alignItems: 'start' }}>
        <Card title={`Videos (${vids?.length ?? '…'})`}>
          <table>
            <thead><tr><th>ID</th><th>Kind</th><th>Title</th><th>Status</th><th>Length</th><th>Updated</th></tr></thead>
            <tbody>
              {(vids || []).map((v) => (
                <tr key={v.id} style={{ cursor: 'pointer' }} onClick={() => setOpenId(v.id)}>
                  <td className="mono">{v.id}</td>
                  <td>{v.kind === 'short' ? 'Short' : 'Long'}</td>
                  <td className="truncate">{v.title || '—'}{v.approved ? ' ✓' : ''}</td>
                  <td><Chip value={v.status} /></td>
                  <td>{fmtDur(v.duration_seconds)}</td>
                  <td className="muted">{fmtTs(v.updated_at)}</td>
                </tr>
              ))}
              {vids && vids.length === 0 && <tr><td colSpan="6" className="empty">No videos yet — production starts after research selects a topic.</td></tr>}
            </tbody>
          </table>
        </Card>
        <div>{openId ? <Detail id={openId} onClose={() => setOpenId(null)} notify={notify} />
          : <Card title="Details"><div className="empty">Select a video to see its script, QC report, policy checks and controls.</div></Card>}</div>
      </div>
    </div>
  )
}
