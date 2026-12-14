import MediaCard from './MediaCard'

export default function MediaCardGrid({ posts, onOpen }) {
  if (posts.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-vault-border p-10 text-center text-sm text-slate-500">
        No media matches the current filters.
      </div>
    )
  }
  return (
    <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4">
      {posts.map((p) => (
        <MediaCard key={p.id} post={p} onOpen={onOpen} />
      ))}
    </div>
  )
}
