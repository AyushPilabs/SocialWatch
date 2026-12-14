const BASE = '/api'

async function request(path, { method = 'GET', body, params } = {}) {
  let url = `${BASE}${path}`
  if (params) {
    const entries = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')
    const qs = new URLSearchParams(entries).toString()
    if (qs) url += `?${qs}`
  }
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    const text = await res.text()
    throw new Error(`${res.status} ${res.statusText}: ${text}`)
  }
  return res
}

export const api = {
  startJob: (payload) => request('/jobs/start', { method: 'POST', body: payload }).then((r) => r.json()),
  listJobs: () => request('/jobs').then((r) => r.json()),
  getJob: (id) => request(`/jobs/${id}`).then((r) => r.json()),
  getRecords: (params) => request('/records', { params }).then((r) => r.json()),
  getStats: (params) => request('/stats', { params }).then((r) => r.json()),
  getCategories: (params) => request('/categories', { params }).then((r) => r.json()),
  getPosts: (params) => request('/posts', { params }).then((r) => r.json()),
  getStorageInfo: () => request('/storage-info').then((r) => r.json()),
  exportUrl: (format, params) => {
    const qs = new URLSearchParams(
      Object.entries({ format, ...params }).filter(([, v]) => v !== undefined && v !== null && v !== ''),
    ).toString()
    return `${BASE}/export?${qs}`
  },
}
