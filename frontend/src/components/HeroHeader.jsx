import { Database, Film, Image as ImageIcon, Plus } from 'lucide-react'

function StatCard({ label, value, icon: Icon }) {
  return (
    <div className="rounded-xl border border-vault-border bg-black/20 p-4">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium uppercase tracking-wider text-slate-400">{label}</span>
        <Icon className="h-4 w-4 text-slate-500" />
      </div>
      <div className="mt-2 text-2xl font-bold text-white">{value}</div>
    </div>
  )
}

export default function HeroHeader({ stats, onRunScrape }) {
  const totalPosts = stats?.totals?.posts ?? 0
  const videos = stats?.videos ?? 0
  const images = stats?.images ?? 0
  const source = (stats?.active_source || 'postgresql').toUpperCase()

  return (
    <div className="rounded-2xl border border-vault-border bg-vault-card p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <span className="inline-block rounded-full border border-fuchsia-500/40 bg-fuchsia-500/10 px-3 py-1 text-xs font-semibold uppercase tracking-wider text-fuchsia-300">
            Scraper Vault &amp; Media Inspector
          </span>
          <h1 className="mt-3 text-3xl font-bold text-white">Scraped Media Vault &amp; Player</h1>
          <p className="mt-2 max-w-xl text-sm text-slate-400">
            Browse every post socialwatch has collected, straight from its PostgreSQL database and local
            media mirror — inspect storage paths, filter by category or platform, and play or download
            any downloaded asset.
          </p>
        </div>
        <button
          onClick={onRunScrape}
          className="flex items-center gap-2 rounded-lg bg-gradient-to-r from-purple-600 via-fuchsia-600 to-pink-500 px-4 py-2 text-sm font-semibold text-white shadow-lg shadow-fuchsia-900/30 hover:brightness-110"
        >
          <Plus className="h-4 w-4" /> Run New Scrape
        </button>
      </div>

      <div className="mt-6 grid grid-cols-2 gap-4 md:grid-cols-4">
        <StatCard label="Total posts" value={totalPosts.toLocaleString()} icon={Database} />
        <StatCard label="Videos / reels" value={videos.toLocaleString()} icon={Film} />
        <StatCard label="Images" value={images.toLocaleString()} icon={ImageIcon} />
        <StatCard label="Active source" value={source} icon={Database} />
      </div>
    </div>
  )
}
