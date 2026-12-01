import { useState } from 'react'

type ExpandableTextProps = {
  text?: string | null
  label?: string
  className?: string
  previewHeight?: string
}

export function ExpandableText({
  text,
  label = 'Text',
  className = '',
  previewHeight = '9rem',
}: ExpandableTextProps) {
  const [expanded, setExpanded] = useState(false)
  const content = text || ''
  if (!content) return null

  return (
    <div className={`expandable-text ${className}`} data-expanded={expanded}>
      <pre
        className="expandable-content"
        style={{ maxHeight: expanded ? 'none' : previewHeight }}
      >
        {content}
      </pre>
      {(content.length > 240 || content.split('\n').length > 6) && (
        <button
          className="text-link expandable-toggle"
          type="button"
          aria-expanded={expanded}
          aria-label={`${expanded ? 'Show Less' : 'Read More'}: ${label}`}
          onClick={() => setExpanded(value => !value)}
        >
          {expanded ? 'Show Less' : 'Read More'}
        </button>
      )}
    </div>
  )
}
