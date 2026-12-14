import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'

import { api } from '../api/client'
import FilterBar from '../components/FilterBar'
import HeroHeader from '../components/HeroHeader'
import InspectorModal from '../components/InspectorModal'
import MediaCardGrid from '../components/MediaCardGrid'
import ScrapeDrawer from '../components/ScrapeDrawer'
import StorageInfoPanel from '../components/StorageInfoPanel'

const emptyFilters = { search: '', platform: '', category: '', media_type: '' }
const PAGE_SIZE = 24

export default function Dashboard() {
  const [stats, setStats] = useState(null)
  const [categories, setCategories] = useState([])
  const [filters, setFilters] = useState(emptyFilters)
  const [posts, setPosts] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)
  const [storageOpen, setStorageOpen] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [selected, setSelected] = useState(null)

  const filterKey = [filters.search, filters.platform, filters.category, filters.media_type].join('|')

  function reload() {
    api.getStats(filters).then(setStats).catch(console.error)
    api.getCategories(filters).then(setCategories).catch(console.error)
  }

  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reload, [filterKey])

  useEffect(() => {
    const id = setTimeout(() => {
      setPage(1)
      setLoading(true)
      api
        .getPosts({ ...filters, page: 1, limit: PAGE_SIZE })
        .then((r) => {
          setPosts(r.posts)
          setTotal(r.total)
        })
        .catch(console.error)
        .finally(() => setLoading(false))
    }, 300) // debounce typing in the search box
    return () => clearTimeout(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterKey])

  function loadMore() {
    const next = page + 1
    setLoading(true)
    api
      .getPosts({ ...filters, page: next, limit: PAGE_SIZE })
      .then((r) => {
        setPosts((prev) => [...prev, ...r.posts])
        setPage(next)
      })
      .catch(console.error)
      .finally(() => setLoading(false))
  }

  const platforms = stats?.filter_options?.platforms || []

  return (
    <div className="mx-auto min-h-screen max-w-7xl space-y-6 bg-vault-bg p-6 text-slate-100">
      <HeroHeader stats={stats} onRunScrape={() => setDrawerOpen(true)} />

      <FilterBar
        filters={filters}
        setFilters={setFilters}
        categories={categories}
        platforms={platforms}
        onReload={reload}
        onToggleStorage={() => setStorageOpen((v) => !v)}
        storageOpen={storageOpen}
        exportUrl={(format) => api.exportUrl(format, { platform: filters.platform, category: filters.category })}
      />

      <StorageInfoPanel open={storageOpen} />

      <div className="text-xs text-slate-500">{total.toLocaleString()} media posts match the current filters</div>

      <MediaCardGrid posts={posts} onOpen={setSelected} />

      {posts.length < total && (
        <div className="flex justify-center">
          <button
            onClick={loadMore}
            disabled={loading}
            className="flex items-center gap-2 rounded-lg border border-vault-border px-5 py-2 text-sm text-slate-300 hover:bg-vault-border disabled:opacity-50"
          >
            {loading && <Loader2 className="h-4 w-4 animate-spin" />} Load more
          </button>
        </div>
      )}

      <ScrapeDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} />
      <InspectorModal post={selected} onClose={() => setSelected(null)} />
    </div>
  )
}
