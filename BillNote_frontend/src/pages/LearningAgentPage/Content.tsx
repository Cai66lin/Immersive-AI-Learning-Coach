import ReactMarkdown, { uriTransformer } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkBreaks from 'remark-breaks'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import rehypeSlug from 'rehype-slug'
import type { ReactNode } from 'react'
import { displayText, safeLink, scrollKnowledgeTarget } from '@/store/learningAgentStore/presentation'
import { apiUrl } from '@/utils/apiBase'
import { knowledgeLink, remarkKnowledgeAnchors } from '@/utils/knowledgeMarkdown'
import 'katex/dist/katex.min.css'

/** 不启用原始HTML，不自动加载课程里的远程图片／脚本。 */
export default function Content({
  text,
  images = {},
  knowledgeLinks = {},
  onKnowledgeLink,
  knowledge = false,
  onNoteLink,
}: {
  text: string
  images?: Record<string, string>
  knowledgeLinks?: Record<string, { unit_id: string; entry_id: string; title: string }>
  onKnowledgeLink?: (unitId: string, entryId: string) => void
  knowledge?: boolean
  onNoteLink?: (noteId: string, anchor: string) => void
}) {
  return (
    <div className="la-markdown">
      <ReactMarkdown
        remarkPlugins={knowledge ? [remarkGfm, remarkMath, remarkKnowledgeAnchors, remarkBreaks] : [remarkGfm]}
        rehypePlugins={knowledge ? [rehypeKatex, rehypeSlug] : []}
        transformImageUri={url => knowledge || /^[a-f0-9]{64}$/.test(images[url] || '') ? url : ''}
        transformLinkUri={url =>
          url.startsWith('knowledge:') && Object.prototype.hasOwnProperty.call(knowledgeLinks, url.slice(10))
            ? url
            : knowledge && knowledgeLink(url) ? url : uriTransformer(url)
        }
        components={{
          a: ({ href, children }: { href?: string; children?: ReactNode }) => {
            const linked = href?.startsWith('knowledge:')
              ? knowledgeLinks[href.slice(10)]
              : undefined
            const note = knowledge && href ? knowledgeLink(href) : null
            const fragment = knowledge && href && /^#[A-Za-z][A-Za-z0-9_-]{0,127}$/.test(href)
            return (
              <a
                href={
                  note ? href : fragment ? href : linked
                    ? `#knowledge-${linked.entry_id}`
                    : href && /^#knowledge-[a-f0-9]{64}$/.test(href)
                      ? href
                      : safeLink(href)
                }
                onClick={
                  note && onNoteLink ? event => {
                    event.preventDefault()
                    onNoteLink(note.noteId, note.anchor)
                  } : fragment ? event => {
                    event.preventDefault()
                    const root = event.currentTarget.closest('[data-markdown-pane]') || event.currentTarget.closest('.la-markdown')
                    const target = Array.from(root?.querySelectorAll<HTMLElement>('[id]') || []).find(row => row.id === href!.slice(1))
                    if (target) scrollKnowledgeTarget(target)
                  } : linked && onKnowledgeLink
                    ? event => {
                        event.preventDefault()
                        onKnowledgeLink(linked.unit_id, linked.entry_id)
                      }
                    : undefined
                }
                target={fragment || note || href?.startsWith('#knowledge-') ? undefined : '_blank'}
                rel="noreferrer noopener"
              >
                {children}
              </a>
            )
          },
          img: ({ alt, src, title }: { alt?: string; src?: string; title?: string; children?: ReactNode }) => {
            let target = src && /^[a-f0-9]{64}$/.test(images[src] || '')
              ? apiUrl(`note-repository/resources/${images[src]}`) : ''
            if (knowledge && src) {
              try {
                const base = new URL(apiUrl('note-repository/resources/'))
                const value = new URL(src, base)
                if (value.origin === base.origin && !value.username && !value.password && !value.search && !value.hash &&
                  /^\/api\/note-repository\/resources\/[a-f0-9]{64}$/.test(value.pathname)) target = value.href
              } catch { /* 非受管地址保留图片说明。 */ }
            }
            return target ? (
              <img
                src={target}
                alt={alt || '课程图示'}
                title={title}
                loading="lazy"
              />
            ) : (
              <span className="la-image-note">{alt || '课程图片'}（需要时回原笔记查看）</span>
            )
          },
        }}
      >
        {knowledge ? text : displayText(text)}
      </ReactMarkdown>
    </div>
  )
}
