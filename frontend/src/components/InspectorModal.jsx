import { useState } from 'react'
import { Check, Copy, Download, ExternalLink, X } from 'lucide-react'

export default function InspectorModal({ post, onClose }) {
  const [copied, setCopied] = useState(false)
  if (!post) return null

  function copyPath() {
    if (!post.local_path) return
    navigator.clipboard.writeText(post.local_path).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    })
  }

  const downloadUrl = post.video_url || post.preview_url

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4" onClick={onClose}>
      <div
        className="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-vault-border bg-vault-card md:flex-row"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-center bg-black md:w-3/5">
          {post.video_url ? (
            <video src={post.video_url} controls autoPlay className="max-h-[80vh] w-full" />
          ) : post.preview_url ? (
            <img src={post.preview_url} alt="" className="max-h-[80vh] w-full object-contain" />
          ) : (
            <div className="p-10 text-sm text-slate-500">No media file was downloaded for this post.</div>
          )}
        </div>

        <div className="flex-1 overflow-y-auto p-5">
          <div className="mb-3 flex items-start justify-between gap-3">
            <div>
              <div className="text-xs uppercase tracking-wide text-fuchsia-400">{post.platform}</div>
              <div className="font-semibold text-white">{post.author?.display_name || post.author?.username}</div>
              {post.author?.username && <div className="text-xs text-slate-500">{post.author.username}</div>}
            </div>
            <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-vault-border hover:text-white">
              <X className="h-5 w-5" />
            </button>
          </div>

          {post.has_undownloaded_video && (
            <div className="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
              This platform's original video file isn't downloaded (policy/technical limitation) — showing
              the thumbnail only. See docs/conclusion.md, Section 5.5.
            </div>
          )}

          <p className="mb-4 whitespace-pre-wrap text-sm text-slate-300">{post.title || post.text || 'No caption.'}</p>

          <dl className="grid grid-cols-2 gap-2 text-xs text-slate-400">
            <div>
              <dt className="text-slate-500">Post ID</dt>
              <dd className="text-slate-200">{post.post_id}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Published</dt>
              <dd className="text-slate-200">
                {post.published_at ? new Date(post.published_at).toLocaleString() : 'unknown'}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Views</dt>
              <dd className="text-slate-200">{post.views ?? '-'}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Likes</dt>
              <dd className="text-slate-200">{post.likes ?? '-'}</dd>
            </div>
            <div className="col-span-2">
              <dt className="text-slate-500">Categories</dt>
              <dd className="text-slate-200">
                {(post.categories || []).map((c) => `${c.category}/${c.subcategory}`).join(', ') || 'uncategorized'}
              </dd>
            </div>
          </dl>

          {post.local_path && (
            <div className="mt-4">
              <div className="mb-1 text-xs text-slate-500">Local file path</div>
              <div className="flex items-center gap-2 rounded-lg border border-vault-border bg-vault-bg px-3 py-2 text-xs">
                <span className="flex-1 truncate text-slate-300">{post.local_path}</span>
                <button onClick={copyPath} className="text-slate-400 hover:text-white">
                  {copied ? <Check className="h-4 w-4 text-emerald-400" /> : <Copy className="h-4 w-4" />}
                </button>
              </div>
            </div>
          )}

          <div className="mt-5 flex gap-2">
            {downloadUrl && (
              <a
                href={downloadUrl}
                download
                className="flex items-center gap-2 rounded-lg bg-gradient-to-r from-purple-600 via-fuchsia-600 to-pink-500 px-4 py-2 text-sm font-semibold"
              >
                <Download className="h-4 w-4" /> Download
              </a>
            )}
            {post.post_url && (
              <a
                href={post.post_url}
                target="_blank"
                rel="noreferrer"
                className="flex items-center gap-2 rounded-lg border border-vault-border px-4 py-2 text-sm text-slate-300 hover:bg-vault-border"
              >
                <ExternalLink className="h-4 w-4" /> Open original
              </a>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
