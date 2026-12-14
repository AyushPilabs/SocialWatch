import { useEffect, useState } from 'react'
import { Loader2, Radio, X } from 'lucide-react'

import { api } from '../api/client'

const emptyForm = {
  category: '',
  subcategory: '',
  keywords: '',
  hashtags: '',
  telegram_channels: '',
  instagram_accounts: '',
  facebook_pages: '',
  trigger_immediate: true,
}

function csv(s) {
  return s
    .split(',')
    .map((x) => x.trim())
    .filter(Boolean)
}

function JobLiveStatus({ jobId }) {
  const [job, setJob] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    let stopped = false
    async function poll() {
      try {
        const j = await api.getJob(jobId)
        if (!stopped) setJob(j)
      } catch (err) {
        if (!stopped) setError(err.message)
      }
    }
    poll()
    const id = setInterval(poll, 5000)
    return () => {
      stopped = true
      clearInterval(id)
    }
  }, [jobId])

  if (error) return <div className="text-sm text-red-400">{error}</div>
  if (!job) {
    return (
      <div className="flex items-center gap-2 text-sm text-slate-400">
        <Loader2 className="h-4 w-4 animate-spin" /> loading job status…
      </div>
    )
  }

  return (
    <div className="mt-4 space-y-3 rounded-xl border border-vault-border bg-vault-bg/60 p-4">
      <div className="flex items-center justify-between">
        <div className="font-medium">
          {job.category} / {job.subcategory}
        </div>
        <span className="flex items-center gap-1 text-xs font-medium uppercase tracking-wide text-emerald-400">
          <Radio className="h-3 w-3" /> {job.status}
        </span>
      </div>
      <div className="text-sm text-slate-300">
        Posts collected so far: <strong>{job.posts_collected}</strong>
      </div>
      <ul className="space-y-1 text-xs text-slate-400">
        {job.platform_jobs.map((p) => (
          <li key={p.platform + p.query} className="flex justify-between border-t border-vault-border/60 pt-1">
            <span>{p.platform}</span>
            <span>{p.status}</span>
            <span>{p.next_run_at ? new Date(p.next_run_at).toLocaleTimeString() : '-'}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

export default function ScrapeDrawer({ open, onClose }) {
  const [form, setForm] = useState(emptyForm)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [jobId, setJobId] = useState(null)

  if (!open) return null

  async function submit(e) {
    e.preventDefault()
    if (!form.category || !form.subcategory) {
      setError('category and subcategory are required')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const res = await api.startJob({
        category: form.category,
        subcategory: form.subcategory,
        keywords: csv(form.keywords),
        hashtags: csv(form.hashtags),
        telegram_channels: csv(form.telegram_channels),
        instagram_accounts: csv(form.instagram_accounts),
        facebook_pages: csv(form.facebook_pages),
        trigger_immediate: form.trigger_immediate,
      })
      setJobId(res.job_id)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  function startAnother() {
    setForm(emptyForm)
    setJobId(null)
    setError(null)
  }

  const field = (name, label, placeholder) => (
    <div key={name}>
      <label className="mb-1 block text-xs text-slate-400">{label}</label>
      <input
        className="w-full rounded-lg border border-vault-border bg-vault-bg px-3 py-2 text-sm outline-none focus:border-fuchsia-500"
        placeholder={placeholder}
        value={form[name]}
        onChange={(e) => setForm((f) => ({ ...f, [name]: e.target.value }))}
      />
    </div>
  )

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/60" onClick={onClose}>
      <div
        className="h-full w-full max-w-md overflow-y-auto border-l border-vault-border bg-vault-card p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold">Run New Scrape</h2>
          <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-vault-border hover:text-white">
            <X className="h-5 w-5" />
          </button>
        </div>

        {!jobId ? (
          <form onSubmit={submit} className="space-y-4">
            <div className="grid grid-cols-1 gap-3">
              {field('category', 'Category *', 'Government_and_Politics')}
              {field('subcategory', 'Subcategory *', 'Elections')}
              {field('keywords', 'Keywords (comma-separated)', 'election commission, चुनाव')}
              {field('hashtags', 'Hashtags (comma-separated)', 'Elections, ECI')}
              {field('telegram_channels', 'Telegram channels', 'channel1, channel2')}
              {field('instagram_accounts', 'Instagram accounts', 'account1, account2')}
              {field('facebook_pages', 'Facebook pages', 'Page1, Page2')}
            </div>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              <input
                type="checkbox"
                checked={form.trigger_immediate}
                onChange={(e) => setForm((f) => ({ ...f, trigger_immediate: e.target.checked }))}
              />
              Run an immediate pass now
            </label>
            {error && <div className="text-sm text-red-400">{error}</div>}
            <button
              type="submit"
              disabled={busy}
              className="w-full rounded-lg bg-gradient-to-r from-purple-600 via-fuchsia-600 to-pink-500 px-4 py-2 text-sm font-semibold disabled:opacity-50"
            >
              {busy ? 'Starting…' : 'Start collecting'}
            </button>
            <p className="text-xs text-slate-500">
              socialwatch collects continuously: this adds the topic, and the always-running background
              workers keep checking it forever on their normal schedule. There is no "finished" state —
              progress grows over time.
            </p>
          </form>
        ) : (
          <div>
            <JobLiveStatus jobId={jobId} />
            <button
              onClick={startAnother}
              className="mt-4 w-full rounded-lg border border-vault-border px-4 py-2 text-sm hover:bg-vault-border"
            >
              Start another topic
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
