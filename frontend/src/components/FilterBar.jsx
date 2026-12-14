import { Download, RefreshCw, Search, Settings2 } from 'lucide-react'

export default function FilterBar({
  filters,
  setFilters,
  categories,
  platforms,
  onReload,
  onToggleStorage,
  storageOpen,
  exportUrl,
}) {
  const set = (k) => (e) => setFilters((f) => ({ ...f, [k]: e.target.value }))

  return (
    <div className="rounded-2xl border border-vault-border bg-vault-card p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
          <input
            className="w-full rounded-lg border border-vault-border bg-vault-bg px-9 py-2 text-sm outline-none focus:border-fuchsia-500"
            placeholder="Search by post id, @username, caption…"
            value={filters.search}
            onChange={set('search')}
          />
        </div>

        <select
          className="rounded-lg border border-vault-border bg-vault-bg px-3 py-2 text-sm"
          value={filters.platform}
          onChange={set('platform')}
        >
          <option value="">All platforms</option>
          {platforms.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>

        <select
          className="rounded-lg border border-vault-border bg-vault-bg px-3 py-2 text-sm"
          value={filters.category}
          onChange={set('category')}
        >
          <option value="">All categories ({categories.length})</option>
          {categories.map((c) => (
            <option key={c.category} value={c.category}>
              {c.category.replace(/_/g, ' ')} ({c.count})
            </option>
          ))}
        </select>

        <select
          className="rounded-lg border border-vault-border bg-vault-bg px-3 py-2 text-sm"
          value={filters.media_type}
          onChange={set('media_type')}
        >
          <option value="">All types</option>
          <option value="video">Videos / Reels</option>
          <option value="image">Images</option>
        </select>

        <button
          onClick={onToggleStorage}
          className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-sm ${
            storageOpen ? 'border-fuchsia-500 text-fuchsia-300' : 'border-vault-border text-slate-300'
          }`}
        >
          <Settings2 className="h-4 w-4" /> Storage Info
        </button>

        <a
          href={exportUrl('csv')}
          className="flex items-center gap-2 rounded-lg border border-vault-border px-3 py-2 text-sm text-slate-300 hover:bg-vault-border"
        >
          <Download className="h-4 w-4" /> CSV
        </a>

        <button
          onClick={onReload}
          className="flex items-center gap-2 rounded-lg bg-gradient-to-r from-purple-600 via-fuchsia-600 to-pink-500 px-4 py-2 text-sm font-semibold"
        >
          <RefreshCw className="h-4 w-4" /> Reload
        </button>
      </div>
    </div>
  )
}
