import { useAppNavigate } from '../reactSupport'
import MarkdownIt from 'markdown-it'
export default function MarkdownContent(props: { content: string }) {
  const router = useAppNavigate()
  const markdown = new MarkdownIt({ html: false, breaks: true, linkify: false })
  markdown.disable('image')
  const defaultValidate = markdown.validateLink
  markdown.validateLink = (value) =>
    defaultValidate(value) &&
    (/^https?:\/\//i.test(value) ||
      /^\/(?!\/)/.test(value) ||
      value.startsWith('#'))
  const rendered = () => markdown.render(props.content)
  function navigate(event: React.MouseEvent) {
    const link = (event.target as HTMLElement).closest('a')
    if (!link) return
    const href = link.getAttribute('href') || ''
    if (href.startsWith('/') && !href.startsWith('//')) {
      event.preventDefault()
      void router(href)
    } else {
      link.setAttribute('rel', 'noopener noreferrer')
      link.setAttribute('target', '_blank')
    }
  }
  const viewRendered = rendered()
  return (
    <>
      <div
        className="markdown"
        onClick={navigate}
        dangerouslySetInnerHTML={{ __html: viewRendered }}
      />
    </>
  )
}
