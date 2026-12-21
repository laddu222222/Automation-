import React from 'react'
import { Card, Chip, useData, fmtTs } from '../components.jsx'
import { api } from '../api.js'

export default function Alerts({ notify }) {
  const { data, reload } = useData('/api/alerts?limit=150', { refresh: 20000 })
  const { data: open } = useData('/api/alerts?open_only=true&limit=50', { refresh: 20000 })

  const ack = async (id) => {
    try { await api.post(`/api/alerts/${id}/ack`); reload() } catch (e) { notify(String(e.message || e), true) }
  }

  const levelChip = (l) => (l === 'critical' ? 'red' : l === 'warning' ? 'yellow' : 'blue')

  return (
    <div>
      <div className="page-title">Alerts & Errors</div>
      <div className="page-sub">
        Every failure is recorded here with its stage — nothing is silently ignored.
        Critical alerts (failed uploads, policy threats, quota exhaustion) also push to Telegram if configured.
      </div>
      <div className="toolbar">
        <span className="chip red">{open?.length ?? 0} open</span>
        <div className="spacer" />
        <button className="btn" onClick={reload}>Refresh</button>
      </div>

      <Card title="Alert log">
        <table>
          <thead><tr><th>Level</th><th>Code</th><th>Message</th><th>When</th><th></th></tr></thead>
          <tbody>
            {(data || []).map((a) => (
              <tr key={a.id} style={{ opacity: a.acknowledged ? 0.55 : 1 }}>
                <td><span className={`chip ${levelChip(a.level)}`}>{a.level}</span></td>
                <td className="mono">{a.code}</td>
                <td>
                  <div className="truncate" style={{ maxWidth: 480 }} title={a.message}>{a.message}</div>
                  {Object.keys(a.context || {}).length > 0 && (
                    <div className="mono muted" style={{ fontSize: 11 }}>{JSON.stringify(a.context).slice(0, 160)}</div>
                  )}
                </td>
                <td className="muted">{fmtTs(a.created_at)}</td>
                <td>{!a.acknowledged && <button className="btn small" onClick={() => ack(a.id)}>Ack</button>}</td>
              </tr>
            ))}
            {data && data.length === 0 && <tr><td colSpan="5" className="empty">No alerts — system is clean.</td></tr>}
          </tbody>
        </table>
      </Card>
    </div>
  )
}
