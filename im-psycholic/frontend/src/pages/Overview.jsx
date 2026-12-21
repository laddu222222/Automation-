import React from 'react'
import { Card, Stat, Chip, useData, fmtTs } from '../components.jsx'
import { api } from '../api.js'

function QuotaBar({ name, b }) {
  const pct = b.limit_units ? Math.min(100, Math.round((b.units / b.limit_units) * 100)) : 0
  const color = b.exceeded ? 'var(--red)' : b.low ? 'var(--orange)' : 'var(--blue)'
  return (
    <div style={{ marginBottom: 12 }}>
      <div className="row" style={{ fontSize: 13 }}>
        <strong style={{ textTransform: 'capitalize' }}>{name}</strong>
        <span className="muted">budget {b.budget_percent}%</span>
        <div className="spacer" />
        <span className="mono">{b.units.toLocaleString()} units{b.limit_units ? ` / ${b.limit_units.toLocaleString()}` : ''}</span>
      </div>
      <div className="bar"><div style={{ width: `${b.limit_units ? pct : Math.min(100, b.share_percent)}%`, background: color }} /></div>
    </div>
  )
}

export default function Overview({ notify }) {
  const { data: ov, error, reload } = useData('/api/status/overview', { refresh: 15000 })
  const { data: prov } = useData('/api/providers', { refresh: 120000 })

  if (error) return <div className="empty">Failed to load: {error}</div>
  if (!ov) return <div className="empty"><span className="spin" /> Loading control room…</div>

  const vs = ov.videos_by_status || []
  const longPublished = vs.filter((v) => v.kind === 'longform' && v.status === 'published').length
  const shortPublished = vs.filter((v) => v.kind === 'short' && v.status === 'published').length
  const readyLong = vs.filter((v) => v.kind === 'longform' && v.status === 'ready_to_publish').length
  const failed = vs.filter((v) => v.status === 'failed').length
  const latest = ov.latest_analytics
  const ypp = latest?.ypp

  return (
    <div>
      <div className="page-title">Channel Overview</div>
      <div className="page-sub">
        {ov.project} · target: 1 long-form/day + {ov.today.shorts_target_min}–{ov.today.shorts_target_max} Shorts ·
        research {ov.schedules.research} / publish {ov.schedules.publish_long} ({ov.schedules.tz})
      </div>

      <div className="grid c4" style={{ marginBottom: 14 }}>
        <Stat label="Long-form published" value={longPublished} sub={`${readyLong} ready in queue`} />
        <Stat label="Shorts published" value={shortPublished} sub="extracted from long-form only" />
        <Stat label="Open alerts" value={ov.open_alerts} sub={ov.open_alerts ? 'needs attention' : 'all clear'} />
        <Stat label="Failed items" value={failed} sub={failed ? 'see Production → retry' : 'none'} />
      </div>

      <div className="grid c2">
        <Card title="Today's production">
          <div className="kv"><span className="k">Long-form</span><span>{ov.today.longform} / {ov.today.longform_target} started</span></div>
          <div className="kv"><span className="k">Shorts</span><span>{ov.today.shorts} ({ov.today.shorts_target_min}–{ov.today.shorts_target_max} target)</span></div>
          <div className="kv"><span className="k">Pipeline stages active</span><span>{ov.handlers?.length} stage handlers</span></div>
          <div className="kv"><span className="k">Topics: queued / reserve</span>
            <span>{(ov.topics_by_status || []).find((t) => t.status === 'queued')?.c || 0} / {(ov.topics_by_status || []).find((t) => t.status === 'reserve')?.c || 0}</span></div>
        </Card>

        <Card title="Job queue" right={<button className="btn small" onClick={reload}>Refresh</button>}>
          {Object.keys(ov.jobs || {}).length === 0 && <div className="muted">Queue empty</div>}
          {Object.entries(ov.jobs || {}).map(([k, v]) => (
            <div className="kv" key={k}><span className="k"><Chip value={k} /></span><span className="mono">{v}</span></div>
          ))}
        </Card>

        <Card title="Gemini quota (internal budgets)">
          {(ov.quota?.buckets && Object.entries(ov.quota.buckets).map(([name, b]) => (
            <QuotaBar key={name} name={name} b={b} />
          ))) || <div className="muted">No usage recorded yet</div>}
          <div className="hint">Internal budget targets: long-form {ov.quota?.budgets_percent?.longform}% · Shorts {ov.quota?.budgets_percent?.shorts}% · reserve {ov.quota?.budgets_percent?.reserve}%</div>
        </Card>

        <Card title="Provider health">
          {prov && Object.entries(prov).filter(([k]) => ['gemini', 'elevenlabs', 'youtube'].includes(k)).map(([k, p]) => (
            <div className="kv" key={k}>
              <span className="k" style={{ textTransform: 'capitalize' }}>{k}</span>
              <span><Chip value={p.ok ? 'ok' : 'failed'} /> <span className="muted">{p.detail}</span></span>
            </div>
          ))}
          {prov && (
            <div className="kv"><span className="k">Video chain</span>
              <span className="mono">{prov.video_chain.map((c) => `${c.name}${c.available ? '' : ' ✕'}`).join(' → ')}</span></div>
          )}
          {prov && <div className="kv"><span className="k">ffmpeg</span><span className="mono muted">{prov.ffmpeg}</span></div>}
        </Card>
      </div>

      {ypp && (
        <div style={{ marginTop: 14 }}>
          <Card title="Monetization progress (official YPP thresholds — never guaranteed)">
            <div className="grid c4">
              <div><div className="muted" style={{ fontSize: 12 }}>Subscribers</div><div className="stat" style={{ fontSize: 22 }}>{ypp.subs.toLocaleString()} <small>/ {(ov.latest_analytics.ypp_thresholds?.subs || 1000).toLocaleString?.() || 1000}</small></div></div>
              <div><div className="muted" style={{ fontSize: 12 }}>Watch hours (est.)</div><div className="stat" style={{ fontSize: 22 }}>{ypp.watch_hours} <small>/ 4000</small></div></div>
              <div><div className="muted" style={{ fontSize: 12 }}>Shorts views 90d</div><div className="stat" style={{ fontSize: 22 }}>{ypp.shorts_views_90d ? ypp.shorts_views_90d.toLocaleString() : '—'} <small>/ 10M</small></div></div>
              <div><div className="muted" style={{ fontSize: 12 }}>Days left in 60-day target</div><div className="stat" style={{ fontSize: 22 }}>{ypp.days_left_in_target}</div></div>
            </div>
            <div className="hint" style={{ marginTop: 8 }}>
              {ypp.eligible ? <b style={{ color: 'var(--green)' }}>Numeric thresholds met — subject to YouTube review.</b>
                : 'Long-form path: 1,000 subs + 4,000 watch hours · Shorts path: 10M Shorts views in 90 days.'}
            </div>
          </Card>
        </div>
      )}
    </div>
  )
}
