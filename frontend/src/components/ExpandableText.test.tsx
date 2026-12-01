import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { ExpandableText } from './ExpandableText'
import '../investigation.css'
import responsiveCss from '../index.css?raw'

afterEach(cleanup)

describe('ExpandableText', () => {
  it('expands and collapses the complete text without changing its content', () => {
    const text = `first line\n${'detail '.repeat(60)}\nlast line`
    const { container } = render(<ExpandableText text={text} label="validation output" />)
    const content = container.querySelector('.expandable-content') as HTMLElement
    expect(content.textContent).toBe(text)
    expect(content.style.maxHeight).toBe('9rem')
    const readMore = screen.getByRole('button', { name: 'Read More: validation output' })
    expect(readMore.getAttribute('aria-expanded')).toBe('false')

    fireEvent.click(readMore)
    expect(screen.getByRole('button', { name: 'Show Less: validation output' }).getAttribute('aria-expanded')).toBe('true')
    expect(content.style.maxHeight).toBe('none')

    fireEvent.click(screen.getByRole('button', { name: 'Show Less: validation output' }))
    expect(screen.getByRole('button', { name: 'Read More: validation output' }).getAttribute('aria-expanded')).toBe('false')
    expect(content.style.maxHeight).toBe('9rem')
    expect(content.textContent).toBe(text)
  })

  it('keeps expansion state independent for each prompt attempt', () => {
    render(
      <>
        <ExpandableText text={'attempt one '.repeat(40)} label="Attempt 1 prompt" />
        <ExpandableText text={'attempt two '.repeat(40)} label="Attempt 2 prompt" />
      </>,
    )
    const first = screen.getByRole('button', { name: 'Read More: Attempt 1 prompt' })
    const second = screen.getByRole('button', { name: 'Read More: Attempt 2 prompt' })

    fireEvent.click(first)

    expect(screen.getByRole('button', { name: 'Show Less: Attempt 1 prompt' }).getAttribute('aria-expanded')).toBe('true')
    expect(second.getAttribute('aria-expanded')).toBe('false')

    fireEvent.click(second)
    expect(screen.getByRole('button', { name: 'Show Less: Attempt 2 prompt' }).getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByRole('button', { name: 'Show Less: Attempt 1 prompt' }).getAttribute('aria-expanded')).toBe('true')
  })

  it('preserves code whitespace and wraps unbroken text', () => {
    const code = 'def run():\n\treturn "value"\n'
    const { container } = render(<ExpandableText text={code} label="source code" />)
    const content = container.querySelector('.expandable-content')!
    const style = getComputedStyle(content)

    expect(content.textContent).toBe(code)
    expect(style.whiteSpace).toBe('pre-wrap')
    expect(style.overflowWrap).toBe('anywhere')
    expect(style.wordBreak).toBe('break-word')
    expect(style.minWidth).toBe('0px')
    expect(style.width).toBe('100%')
    expect(style.maxWidth).toBe('100%')
    expect(style.boxSizing).toBe('border-box')
  })

  it('keeps long URLs, paths, JSON, stack traces, logs, and unbroken strings intact', () => {
    const contents = [
      `https://example.invalid/${'long-url-segment/'.repeat(100)}`,
      `C:\\${'long-directory-name\\'.repeat(80)}file.py`,
      JSON.stringify({ payload: 'x'.repeat(1800) }),
      `at ${'module.'.repeat(100)}function (/repo/${'nested/'.repeat(80)}file.py:12:34)`,
      `${'ERROR: dependency installation failed\n'.repeat(40)}final line`,
      'UNBROKEN'.repeat(300),
    ]

    const { container } = render(
      <>
        {contents.map((text, index) => (
          <ExpandableText key={index} text={text} label={`long content ${index}`} />
        ))}
      </>,
    )

    const blocks = [...container.querySelectorAll('.expandable-content')]
    expect(blocks).toHaveLength(contents.length)
    blocks.forEach((block, index) => {
      expect(block.textContent).toBe(contents[index])
      expect(getComputedStyle(block).overflowWrap).toBe('anywhere')
      expect(screen.getByRole('button', { name: `Read More: long content ${index}` })).toBeTruthy()
    })
  })

  it('uses a single-column detail layout on narrow screens', () => {
    expect(responsiveCss).toMatch(
      /@media\(max-width:1100px\)\{[\s\S]*?\.detail-grid\{grid-template-columns:minmax\(0,1fr\)\}/,
    )
  })
})
