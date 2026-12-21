const TOKEN_KEY = 'psycholic_token'

export function getToken() { return localStorage.getItem(TOKEN_KEY) || '' }
export function setToken(t) { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY) }

async function req(method, path, body) {
  const headers = { 'Content-Type': 'application/json' }
  const tok = getToken()
  if (tok) headers.Authorization = `Bearer ${tok}`
  const res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined })
  if (res.status === 401) {
    setToken('')
    if (!path.includes('/auth/login')) window.dispatchEvent(new Event('psycholic:unauthorized'))
    throw new Error('unauthorized')
  }
  const text = await res.text()
  let data = {}
  try { data = text ? JSON.parse(text) : {} } catch { data = { detail: text } }
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || res.status))
  return data
}

export const api = {
  login: (username, password) => req('POST', '/api/auth/login', { username, password }),
  get: (p) => req('GET', p),
  post: (p, b) => req('POST', p, b || {}),
  put: (p, b) => req('PUT', p, b || {}),
}

export async function loginFlow(username, password) {
  const r = await api.login(username, password)
  setToken(r.token)
  return r
}
