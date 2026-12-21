import React from 'react'
import { Card, Stat, Chip, useData, fmtTs } from '../components.jsx'
import { api } from '../api.js'

export default function Analytics({ notify }) {
  const { data, reload } = useData('/api/analytics?limit=30', { refresh: 60000 })
  const latest = data?.snapshots?.[0]?.metrics
  const ypp = latest?.ypp

  const sync = async () => {
    try {
      await api.post('/api/analytics/sync')
      notify('Analytics sync queued (YouTube API)')
    } catch (e) { notify(String(e.message || e), true) }
  }

  return (
    <div>
      <div className="page-title">Growth & Analytics</div>
      <div className="page-sub">
        Real YouTube numbers only — no estimated or fabricated metrics. The Learning Feedback Loop
        feeds these results back into topic scoring.
      </div>
      <div className="toolbar">
        <button className="btn accent" onClick={sync}>Sync now</button>
        <div className="spacer" />
        <span className="muted">{data?.snapshots?.length ?? 0} snapshots</span>
      </div>

      {!latest && <Card title="No data yet"><div className="empty">Run a sync (needs YouTube OAuth configured) or wait for the daily 06:00 IST schedule.</div></Card>}

      {latest && (
        <>
          <div className="grid c4" style={{ marginBottom: 14 }}>
            <Stat label="Subscribers" value={(latest.subscribers ?? 0).toLocaleString()} sub={`${ypp?.subs_met ? '✓' : ''} threshold 1,000`} />
            <Stat label="Total views" value={(latest.total_views ?? 0).toLocaleString()} />
            <Stat label="Watch hours (est.)" value={latest.watch_hours_estimate ?? '—'} sub="threshold 4,000 (12 months)" />
            <Stat label="Videos on channel" value={latest.total_videos ?? '—'} />
          </div>

          {ypp && (
            <Card title="YPP eligibility tracker" style={{ marginBottom: 14 }}>
              <div className="row">
                <Chip value={ypp.subs_met ? 'pass' : 'fail'} /> <span>1,000 subscribers</span>
                <Chip value={ypp.watch_hours_met ? 'pass' : 'fail'} /> <span>4,000 valid public watch hours</span>
                <Chip value={ypp.shorts_path_met ? 'pass' : ypp.shorts_views_90d == null ? 'pending' : 'fail'} />
                <span>10M Shorts views / 90 days {ypp.shorts_views_90d != null ? `(${ypp.shorts_views_90d.toLocaleString()})` : '(data unavailable)'}</span>
              </div>
              <div className="hint" style={{ marginTop: 8 }}>
                {ypp.eligible ? <b style={{ color: 'var(--green)' }}>Numeric thresholds met — final eligibility is YouTube's decision.</b>
                  : `60-day target: ${ypp.days_left_in_target} days remaining. Not guaranteed.`}
              </div>
            </Card>
          )}

          <Card title="Per-video performance">
            <table>
              <thead><tr><th>Title</th><th>Views</th><th>Likes</th><th>Comments</th><th>CTR</th><th>Avg view</th><th>Published</th></tr></thead>
              <tbody>
                {(latest.videos || []).map((v) => (
                  <tr key={v.video_id}>
                    <td className="truncate" style={{ maxWidth: 320 }}>
                      <a href={`https://youtu.be/${v.video_id}`} target="_blank" rel="noreferrer">{v.title}</a>
                    </td>
                    <td>{(v.views ?? 0).toLocaleString()}</td>
                    <td>{(v.likes ?? 0).toLocaleString()}</td>
                    <td>{(v.comments ?? 0).toLocaleString()}</td>
                    <td>{v.ctr_percent != null ? `${v.ctr_percent.toFixed(1)}%` : <span className="muted">n/a</span>}</td>
                    <td>{v.avg_view_duration_s != null ? `${Math.round(v.avg_view_duration_s)}s` : <span className="muted">n/a</span>}</td>
                    <td className="muted">{v.published_at ? new Date(v.published_at).toLocaleDateString() : '—'}</td>
                  </tr>
                ))}
                {!(latest.videos || []).length && <tr><td colSpan="7" className="empty">No videos reported yet.</td></tr>}
              </tbody>
            </table>
          </Card>
        </>
      )}

      {data?.snapshots?.length > 1 && (
        <Card title="Snapshot history" right={null}>
          <table>
            <thead><tr><th>Captured</th><th>Subs</th><th>Views</th><th>Watch h</th></tr></thead>
            <tbody>
              {data.snapshots.map((s, i) => (
                <tr key={i}>
                  <td className="muted">{fmtTs(s.captured_at)}</td>
                  <td>{s.metrics.subscribers ?? '—'}</td>
                  <td>{s.metrics.total_views ?? '—'}</td>
                  <td>{s.metrics.watch_hours_estimate ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  )
}
