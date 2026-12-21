import React, { useEffect, useState } from 'react'
import { getToken, setToken, loginFlow } from './api.js'
import { Toast } from './components.jsx'
import Overview from './pages/Overview.jsx'
import Production from './pages/Production.jsx'
import Research from './pages/Research.jsx'
import Agents from './pages/Agents.jsx'
import Jobs from './pages/Jobs.jsx'
import Analytics from './pages/Analytics.jsx'
import Quota from './pages/Quota.jsx'
import Alerts from './pages/Alerts.jsx'
import Settings from './pages/Settings.jsx'

const NAV = [
  ['overview', '◉ Overview'],
  ['production', '▶ Production'],
  ['research', '◆ Research'],
  ['agents', '☰ Agents (50)'],
  ['jobs', '⟳ Jobs'],
  ['analytics', '↗ Analytics'],
  ['quota', '◔ Gemini Quota'],
  ['alerts', '⚠ Alerts'],
  ['settings', '⚙ Settings'],
]

function Login({ onDone }) {
  const [u, setU] = useState('')
  const [p, setP] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setErr('')
    try {
      await loginFlow(u, p)
      onDone()
    } catch (e2) {
      setErr(e2.message || 'login failed')
    } finally { setBusy(false) }
  }
  return (
    <div className="login-wrap">
      <form className="login-card" onSubmit={submit}>
        <div className="brand">I'M <em>PSYCHOLIC</em></div>
        <div className="sub">AI-Powered YouTube Automation · Control Room</div>
        <div className="field">
          <label>Username</label>
          <input value={u} onChange={(e) => setU(e.target.value)} autoFocus autoComplete="username" />
        </div>
        <div className="field">
          <label>Password</label>
          <input type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" />
        </div>
        <button className="btn-primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        {err && <div className="error">{err}</div>}
      </form>
    </div>
  )
}

export default function App() {
  const [authed, setAuthed] = useState(!!getToken())
  const [tab, setTab] = useState('overview')
  const [openAlerts, setOpenAlerts] = useState(0)
  const [stopped, setStopped] = useState(false)
  const [paused, setPaused] = useState(false)
  const [toast, setToast] = useState({ msg: '', isErr: false })

  const notify = (msg, isErr = false) => setToast({ msg, isErr })

  useEffect(() => {
    const onUnauth = () => setAuthed(false)
    window.addEventListener('psycholic:unauthorized', onUnauth)
    return () => window.removeEventListener('psycholic:unauthorized', onUnauth)
  }, [])

  // poll global state for banners + alert badge
  useEffect(() => {
    if (!authed) return undefined
    let alive = true
    const load = async () => {
      try {
        const { api } = await import('./api.js')
        const ov = await api.get('/api/status/overview')
        if (!alive) return
        setOpenAlerts(ov.open_alerts || 0)
        setStopped(!!ov.emergency_stop)
        setPaused(!!ov.publish_paused)
      } catch { /* handled by 401 listener */ }
    }
    load()
    const t = setInterval(load, 20000)
    return () => { alive = false; clearInterval(t) }
  }, [authed])

  if (!authed) return <Login onDone={() => setAuthed(true)} />

  const pages = { overview: Overview, production: Production, research: Research, agents: Agents,
                  jobs: Jobs, analytics: Analytics, quota: Quota, alerts: Alerts, settings: Settings }
  const Page = pages[tab] || Overview

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">I'M <em>PSYCHOLIC</em></div>
        <div className="niche">Dark Psychology · Self-Improvement</div>
        {NAV.map(([id, label]) => (
          <button key={id} className={`nav-btn ${tab === id ? 'active' : ''}`}
                  onClick={() => setTab(id)}>
            {label}
            {id === 'alerts' && openAlerts > 0 && <span className="badge">{openAlerts}</span>}
          </button>
        ))}
        <div style={{ padding: '18px 8px' }}>
          <button className="btn small" style={{ width: '100%' }}
                  onClick={() => { setToken(''); setAuthed(false) }}>
            Sign out
          </button>
        </div>
      </aside>
      <main className="main">
        {stopped && (
          <div className="alert-banner stop">
            EMERGENCY STOP ACTIVE — production and publishing are halted.{' '}
            <button className="btn small" onClick={() => setTab('settings')}>Open Settings</button>
          </div>
        )}
        {!stopped && paused && (
          <div className="alert-banner pause">
            Publishing paused — production continues, nothing will be uploaded.
          </div>
        )}
        <Page notify={notify} />
      </main>
      <Toast msg={toast.msg} isErr={toast.isErr} onClose={() => setToast({ msg: '', isErr: false })} />
    </div>
  )
}
