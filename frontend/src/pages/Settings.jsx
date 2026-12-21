import React, { useEffect, useState } from 'react'
import { Card, useData } from '../components.jsx'
import { api } from '../api.js'

export default function Settings({ notify }) {
  const { data, reload } = useData('/api/settings')
  const { data: prov } = useData('/api/providers')
  const [shortsTimes, setShortsTimes] = useState('')
  const [researchTime, setResearchTime] = useState('')
  const [publishTime, setPublishTime] = useState('')

  useEffect(() => {
    if (!data) return
    setShortsTimes((data.shorts_publish_times || []).join(', '))
    setResearchTime(data.research_time || '')
    setPublishTime(data.publish_time || '')
  }, [data])

  const kv = data?.kv || {}
  const isOn = (k) => kv[k] === '1'

  const patch = async (body, msg) => {
    try { await api.put('/api/settings', body); notify(msg); reload() }
    catch (e) { notify(String(e.message || e), true) }
  }

  const saveTimes = async () => {
    const times = shortsTimes.split(',').map((s) => s.trim()).filter(Boolean)
    try {
      await api.put('/api/settings', {
        shorts_publish_times: times,
        research_time: researchTime || undefined,
        publish_time: publishTime || undefined,
      })
      notify('Schedule saved. Shorts publish ONLY at these configured times.')
      reload()
    } catch (e) { notify(String(e.message || e), true) }
  }

  return (
    <div>
      <div className="page-title">Settings & Emergency Controls</div>
      <div className="page-sub">
        The emergency stop halts ALL production and publishing immediately. Resume re-enables it.
        Nothing here ever deletes videos or performs irreversible account actions.
      </div>

      <div className="grid c2" style={{ alignItems: 'start' }}>
        <Card title="Safety controls">
          <div className="kv">
            <span className="k">Emergency stop<br /><span className="muted" style={{ fontSize: 11 }}>stops orchestrator + all publishing</span></span>
            <button className={`btn ${isOn('emergency_stop') ? 'accent' : 'danger'}`}
                    onClick={() => patch({ emergency_stop: !isOn('emergency_stop') },
                      isOn('emergency_stop') ? 'Emergency stop lifted' : 'EMERGENCY STOP activated')}>
              {isOn('emergency_stop') ? 'STOPPED — click to resume' : 'Activate emergency stop'}
            </button>
          </div>
          <div className="kv">
            <span className="k">Pause publishing<br /><span className="muted" style={{ fontSize: 11 }}>production continues, uploads held</span></span>
            <button className={`btn ${isOn('publish_paused') ? 'accent' : ''}`}
                    onClick={() => patch({ publish_paused: !isOn('publish_paused') },
                      isOn('publish_paused') ? 'Publishing resumed' : 'Publishing paused')}>
              {isOn('publish_paused') ? 'Paused — click to resume' : 'Pause publishing'}
            </button>
          </div>
          <div className="kv">
            <span className="k">Manual approval gate<br /><span className="muted" style={{ fontSize: 11 }}>operator approves before any upload</span></span>
            <button className={`btn ${isOn('require_manual_approval') ? 'accent' : ''}`}
                    onClick={() => patch({ require_manual_approval: !isOn('require_manual_approval') },
                      'Approval gate updated')}>
              {isOn('require_manual_approval') ? 'ON — approve each video' : 'OFF — auto-publish when gates pass'}
            </button>
          </div>
        </Card>

        <Card title="Schedules (Asia/Kolkata)">
          <div className="field"><label>Topic research (daily)</label>
            <input value={researchTime} onChange={(e) => setResearchTime(e.target.value)} placeholder="03:00" /></div>
          <div className="field"><label>Long-form publishing (daily)</label>
            <input value={publishTime} onChange={(e) => setPublishTime(e.target.value)} placeholder="03:00" /></div>
          <div className="field"><label>Shorts publishing times (comma-separated,24h) — empty = Shorts stay queued</label>
            <input value={shortsTimes} onChange={(e) => setShortsTimes(e.target.value)} placeholder="09:30, 14:00, 19:30" /></div>
          <button className="btn accent" onClick={saveTimes}>Save schedule</button>
          <div className="hint" style={{ marginTop: 10 }}>
            Analytics sync: {data?.research_time ? 'daily 06:00 IST (config file)' : 'daily 06:00 IST'} ·
            research runs independently of publishing — it never delays an already-completed video.
          </div>
        </Card>

        <Card title="Configuration">
          <div className="kv"><span className="k">Video provider chain</span><span className="mono">{(data?.video_provider_order || []).join(' → ')}</span></div>
          <div className="kv"><span className="k">Budgets (long/shorts/reserve)</span>
            <span className="mono">{data?.budgets?.longform}% / {data?.budgets?.shorts}% / {data?.budgets?.reserve}%</span></div>
          <div className="kv"><span className="k">Secrets</span><span className="muted">loaded from backend/.env — never shown here</span></div>
          {prov && (
            <>
              <div className="kv"><span className="k">ffmpeg</span><span className="mono muted">{prov.ffmpeg}</span></div>
              <div className="kv"><span className="k">Gemini</span><span>{prov.gemini.ok ? '✓ connected' : `✕ ${prov.gemini.detail}`}</span></div>
              <div className="kv"><span className="k">ElevenLabs</span><span>{prov.elevenlabs.ok ? '✓ connected' : `✕ ${prov.elevenlabs.detail}`}</span></div>
              <div className="kv"><span className="k">YouTube</span><span>{prov.youtube.ok ? `✓ ${prov.youtube.detail}` : `✕ ${prov.youtube.detail}`}</span></div>
            </>
          )}
        </Card>

        <Card title="Operator notes">
          <ul style={{ paddingLeft: 18, color: 'var(--muted)', fontSize: 13, lineHeight: 1.8 }}>
            <li>Keep the AntiGem app open and the phone charging for overnight 03:00 IST jobs.</li>
            <li>Place licensed music in <code>assets/bgm/</code> with a <code>licenses.json</code> record — unlicensed tracks are never used.</li>
            <li>Failed videos can be retried from Production without restarting the whole pipeline.</li>
            <li>Serious policy issues pause publishing automatically and require your review.</li>
            <li>The system never disputes claims, deletes videos or generates fake engagement.</li>
          </ul>
        </Card>
      </div>
    </div>
  )
}
