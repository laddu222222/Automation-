import React, { useCallback, useEffect, useState } from 'react'
import { api, getToken, setToken } from './api.js'

export function Chip({ value }) {
  if (value === null || value === undefined || value === '') return null
  const v = String(value)
  const map = {
    published: 'green', done: 'green', ok: 'green', pass: 'green', approved: 'green',
    eligible: 'green', uploaded: 'green', ready_to_publish: 'blue', queued: 'blue',
    script_ready: 'purple', producing: 'yellow', rendering: 'yellow', researching: 'yellow',
    quality_check: 'orange', publishing: 'orange', pending: 'gray', created: 'gray',
    failed: 'red', dead: 'red', reject: 'red', fail: 'red', cancelled: 'gray',
    reserve: 'blue', rejected: 'red', paused: 'red', running: 'yellow', retry: 'orange',
    awaiting_approval: 'purple', gates: 'yellow', shorts_qc: 'orange',
  }
  return <span className={`chip ${map[v] || 'gray'}`}>{v.replace(/_/g, ' ')}</span>
}

export function Card({ title, children, right }) {
  return (
    <div className="card">
      {(title || right) && (
        <div className="row" style={{ marginBottom: 10 }}>
          <h3 style={{ margin: 0 }}>{title}</h3>
          <div className="spacer" />
          {right}
        </div>
      )}
      {children}
    </div>
  )
}

export function Stat({ label, value, sub }) {
  return (
    <div className="card">
      <h3>{label}</h3>
      <div className="stat">{value}</div>
      {sub && <div className="hint">{sub}</div>}
    </div>
  )
}

export function useData(path, { refresh = 0, enabled = true } = {}) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const load = useCallback(async () => {
    if (!enabled) return
    setLoading(true)
    try {
      const d = await api.get(path)
      setData(d)
      setError('')
    } catch (e) {
      if (e.message !== 'unauthorized') setError(String(e.message || e))
    } finally {
      setLoading(false)
    }
  }, [path, enabled])
  useEffect(() => {
    load()
    if (!refresh) return undefined
    const t = setInterval(load, refresh)
    return () => clearInterval(t)
  }, [load, refresh])
  return { data, error, loading, reload: load, setData }
}

export function Toast({ msg, isErr, onClose }) {
  useEffect(() => {
    if (!msg) return undefined
    const t = setTimeout(onClose, 4200)
    return () => clearTimeout(t)
  }, [msg, onClose])
  if (!msg) return null
  return <div className={`toast ${isErr ? 'err' : ''}`}>{msg}</div>
}

export function fmtTs(ts) {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString(undefined, {
    day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit',
  })
}

export function fmtDur(s) {
  if (s === null || s === undefined) return '—'
  const m = Math.floor(s / 60), sec = Math.round(s % 60)
  return m ? `${m}m ${sec}s` : `${sec}s`
}

export { getToken, setToken }
