import React, { useState } from 'react'
import { Card, useData } from '../components.jsx'
import { api } from '../api.js'

function Bucket({ name, b }) {
  const pct = b.limit_units ? Math.min(100, Math.round((b.units / b.limit_units) * 100)) : 0
  const color = b.exceeded ? 'var(--red)' : b.low ? 'var(--orange)' : 'var(--blue)'
  return (
    <Card title={`${name} — internal budget ${b.budget_percent}%`}>
      <div className="row" style={{ fontSize: 15 }}>
        <b className="mono">{b.units.toLocaleString()}</b>
        <span className="muted">units used (24h window)</span>
        <div className="spacer" />
        <span className="muted">{b.share_percent}% of usage</span>
      </div>
      <div className="bar" style={{ height: 10 }}>
        <div style={{ width: `${b.limit_units ? pct : Math.min(100, b.share_percent)}%`, background: color }} />
      </div>
      <div className="hint">
        {b.limit_units
          ? `Internal limit ${b.limit_units.toLocaleString()} units · ${b.exceeded ? 'EXCEEDED — bucket paused' : b.low ? 'approaching limit' : 'within budget'}`
          : 'Set an allowance to enforce internal limits per bucket.'}
      </div>
    </Card>
  )
}

export default function Quota({ notify }) {
  const { data, reload } = useData('/api/quota', { refresh: 30000 })
  const [allowance, setAllowance] = useState('')

  const save = async () => {
    try {
      await api.post('/api/quota/allowance', { units: parseInt(allowance, 10) || 0 })
      notify('Allowance saved — buckets now enforce internal limits')
      reload()
    } catch (e) { notify(String(e.message || e), true) }
  }

  return (
    <div>
      <div className="page-title">Gemini Quota Protection</div>
      <div className="page-sub">
        Internal budget targets: long-form 80% · Shorts 15% · emergency reserve 5%.
        These are our own accounting limits (tracked from provider-reported usage), not official
        Gemini-enforced allocations. When a bucket hits its limit, that work pauses safely and alerts fire.
      </div>

      <div className="grid c3" style={{ marginBottom: 14 }}>
        {(data?.buckets && Object.entries(data.buckets).map(([k, b]) => <Bucket key={k} name={k} b={b} />))}
        {!data?.buckets && <Card><div className="empty">Loading…</div></Card>}
      </div>

      <Card title="Settings">
        <div className="row">
          <div style={{ flex: 1 }}>
            <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
              Monthly Gemini allowance (units) — optional; enables per-bucket hard limits
            </div>
            <input type="number" placeholder={data?.allowance_units ? String(data.allowance_units) : 'e.g. 50000000'}
                   value={allowance} onChange={(e) => setAllowance(e.target.value)} />
          </div>
          <button className="btn accent" style={{ alignSelf: 'flex-end' }} onClick={save}>Save</button>
        </div>
        <div className="hint" style={{ marginTop: 10 }}>
          Total tracked usage (24h): <b className="mono">{(data?.gemini_units_total ?? 0).toLocaleString()}</b> Gemini units ·
          {' '}ElevenLabs characters and video-provider calls are tracked separately per stage/video.
        </div>
      </Card>
    </div>
  )
}
