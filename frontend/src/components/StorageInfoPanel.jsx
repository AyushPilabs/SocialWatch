import { useEffect, useState } from 'react'
import { Database, FolderOpen } from 'lucide-react'

import { api } from '../api/client'

export default function StorageInfoPanel({ open }) {
  const [info, setInfo] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    if (!open) return
    api.getStorageInfo().then(setInfo).catch((err) => setError(err.message))
  }, [open])

  if (!open) return null

  return (
    <div className="rounded-2xl border border-vault-border bg-vault-card p-5">
      <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-200">
        <Database className="h-4 w-4" /> Storage &amp; database (read-only)
      </h3>
      {error && <div className="text-sm text-red-400">{error}</div>}
      {!info && !error && <div className="text-sm text-slate-500">loading…</div>}
      {info && (
        <div className="grid gap-3 text-sm md:grid-cols-2">
          <div>
            <div className="text-xs uppercase tracking-wide text-slate-500">Database</div>
            <div className="mt-1 text-slate-200">
              {info.database.engine} — {info.database.host}:{info.database.port}/{info.database.name}
            </div>
          </div>
          <div>
            <div className="flex items-center gap-1 text-xs uppercase tracking-wide text-slate-500">
              <FolderOpen className="h-3 w-3" /> Data directory
            </div>
            <div className="mt-1 break-all text-slate-200">{info.data_dir}</div>
          </div>
          <div>
            <div className="text-xs uppercase tracking-wide text-slate-500">Exports directory</div>
            <div className="mt-1 break-all text-slate-200">{info.exports_dir}</div>
          </div>
          <div>
            <div className="text-xs uppercase tracking-wide text-slate-500">State directory</div>
            <div className="mt-1 break-all text-slate-200">{info.state_dir}</div>
          </div>
        </div>
      )}
      <p className="mt-3 text-xs text-slate-500">
        There's no SQLite file or editable path here — this project stores everything in PostgreSQL plus
        the file mirror above, both controlled by the collector's own config.toml. This panel reports the
        live configuration; it doesn't change it.
      </p>
    </div>
  )
}
