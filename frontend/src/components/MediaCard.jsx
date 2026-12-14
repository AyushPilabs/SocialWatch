import { Film, Image as ImageIcon, Play } from 'lucide-react'

const KIND_BADGE = {
  video: { label: 'VIDEO', className: 'bg-rose-500/90 text-white' },
  image: { label: 'IMAGE', className: 'bg-teal-500/90 text-white' },
}

export default function MediaCard({ post, onOpen }) {
  const badge = KIND_BADGE[post.media_kind] || { label: post.platform.toUpperCase(), className: 'bg-slate-600/90 text-white' }
  const category = post.categories?.[0]
  const handle = post.author?.username || post.author?.display_name || post.platform

  return (
    <button
      onClick={() => onOpen(post)}
      className="group relative aspect-[4/5] overflow-hidden rounded-2xl border border-vault-border bg-black/40 text-left"
    >
      {post.preview_url ? (
        <img
          src={post.preview_url}
          alt=""
          className="h-full w-full object-cover transition group-hover:scale-105"
          loading="lazy"
        />
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-vault-card text-slate-600">
          {post.media_kind === 'video' ? <Film className="h-10 w-10" /> : <ImageIcon className="h-10 w-10" />}
        </div>
      )}

      <div className="absolute inset-0 bg-gradient-to-t from-black/80 via-black/10 to-transparent" />

      <span className={`absolute left-2 top-2 rounded-full px-2 py-0.5 text-[10px] font-bold tracking-wide ${badge.className}`}>
        {badge.label}
      </span>
      {category && (
        <span className="absolute right-2 top-2 max-w-[70%] truncate rounded-full bg-black/60 px-2 py-0.5 text-[10px] text-slate-200 backdrop-blur">
          {category.category.replace(/_/g, ' ')}
        </span>
      )}

      {post.media_kind === 'video' && (
        <span className="absolute inset-0 flex items-center justify-center">
          <span className="flex h-12 w-12 items-center justify-center rounded-full bg-black/50 backdrop-blur">
            <Play className="h-5 w-5 fill-white text-white" />
          </span>
        </span>
      )}

      <div className="absolute inset-x-0 bottom-0 flex items-center justify-between gap-2 px-2 pb-2 text-xs text-white">
        <span className="truncate font-medium">{handle}</span>
        <span className="shrink-0 text-slate-300">{post.post_id?.slice(0, 14)}</span>
      </div>
    </button>
  )
}
