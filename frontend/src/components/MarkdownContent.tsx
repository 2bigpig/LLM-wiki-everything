import { useMemo, type MouseEvent } from 'react'
import { useAppNavigate } from '../reactSupport'
import MarkdownIt from 'markdown-it'

const markdown = new MarkdownIt({ html: false, breaks: true, linkify: false }).disable('image')
const defaultValidate = markdown.validateLink
markdown.validateLink = (value) => defaultValidate(value) &&
  (/^https?:\/\//i.test(value) || /^\/(?!\/)/.test(value) || value.startsWith('#'))

export function parseMarkdown(content: string, headingPrefix?: string) {
  const tokens = markdown.parse(content, {})
  const headings: { id: string; label: string }[] = []
  const counts = new Map<string, number>()
  if (headingPrefix) {
    for (const [index, token] of tokens.entries()) {
      if (token.type !== 'heading_open') continue
      const label = tokens[index + 1].children?.map(child => child.content).join('').trim()
      if (!label) continue
      const key = label.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '') || 'heading'
      const count = (counts.get(key) ?? 0) + 1
      counts.set(key, count)
      const id = `${headingPrefix}-${key}-${count}`
      token.attrSet('id', id)
      token.attrSet('tabindex', '-1')
      headings.push({ id, label })
    }
  }
  const firstParagraph = tokens.findIndex(token => token.type === 'paragraph_open' && token.level === 0)
  const excerpt = firstParagraph < 0 ? '' : tokens[firstParagraph + 1].children
    ?.filter(token => token.type === 'text' || token.type === 'code_inline')
    .map(token => token.content).join('').trim() ?? ''
  return { html: markdown.renderer.render(tokens, markdown.options, {}), headings, excerpt }
}

export default function MarkdownContent(props: ({ content: string } | { parsed: ReturnType<typeof parseMarkdown> }) & {
  onLink?: (link: HTMLAnchorElement) => boolean
}) {
  const router = useAppNavigate()
  const content = 'content' in props ? props.content : undefined
  const parsed = useMemo(() => content === undefined ? null : parseMarkdown(content), [content])
  const html = 'parsed' in props ? props.parsed.html : parsed?.html ?? ''
  function navigate(event: MouseEvent) {
    const link = (event.target as HTMLElement).closest('a')
    if (!link) return
    if (props.onLink?.(link)) {
      event.preventDefault()
      return
    }
    const href = link.getAttribute('href') || ''
    if (href.startsWith('/') && !href.startsWith('//')) {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      event.preventDefault()
      void router(href)
    } else if (!href.startsWith('#')) {
      link.setAttribute('rel', 'noopener noreferrer')
      link.setAttribute('target', '_blank')
    }
  }
  return <div className="markdown" onClick={navigate} dangerouslySetInnerHTML={{ __html: html }} />
}
