import { describe, expect, it } from 'vitest'
import { applyEvent, focusOf, focusValue, namesIn, newest, type Conversation, type Message } from './conversation'
import { inline, insideApp, parseMarkdown, pieces, spokenText } from './answerText'

const message = (change: Partial<Message> = {}): Message => ({
  id: 'm', number: 2, author: 'luna', status: 'answering', content: 'Half', focus: {}, steps: [], sources: [], memories: [], unverified: [], answers: [], proposals: [],
  model: null, error_code: null, error_message: null, last_seq: 3, created_at: '2026-01-01T00:00:00Z', ...change,
})
const chat = (m: Message): Conversation => ({ id: 'c', project_id: 'p', title: 'T', created_at: '', updated_at: '', messages: [m], words: {} })

describe('safe Markdown', () => {
  it('reads what an answer needs', () => {
    const blocks = parseMarkdown('## Sales\n\nUp **12%** in `value_3`.\n\n1. First\n2. Second\n\n| Region | Total |\n|---|--:|\n| North | 5 |\n| A \\| B | 6 |')
    expect(blocks.map((b) => b.kind)).toEqual(['heading', 'paragraph', 'list', 'table'])
    expect(blocks[3]).toMatchObject({ head: [[{ text: 'Region' }], [{ text: 'Total' }]], rows: [[[{ text: 'North' }], [{ text: '5' }]], [[{ text: 'A | B' }], [{ text: '6' }]]] })
  })
  it('keeps HTML, scripts and images as plain text', () => {
    const drawn = JSON.stringify(parseMarkdown('<img src=x onerror=alert(1)> <script>alert(1)</script> ![pixel](https://evil.example/p.png?d=secret)'))
    expect(drawn).not.toContain('"link"')
    expect(drawn).not.toContain('evil.example')
    expect(parseMarkdown('<b>x</b>')).toEqual([{ kind: 'paragraph', children: [{ kind: 'text', text: '<b>x</b>' }] }])
  })
  it('links only inside the app', () => {
    for (const bad of ['https://evil.example', '//evil.example', '/\\evil.example', 'javascript:alert(1)', 'data:text/html,x', 'mailto:a@b.c', '/a b', '\\\\host']) expect(insideApp(bad)).toBe(false)
    expect(insideApp('/runs/1a2b/model?stage=train#top')).toBe(true)
    expect(inline('[click](https://evil.example/x)')).toEqual([{ kind: 'text', text: 'click' }])
    expect(inline('[the run](/runs/1)')).toEqual([{ kind: 'link', to: '/runs/1', children: [{ kind: 'text', text: 'the run' }] }])
  })
  it('leaves names with underscores and lone marks alone', () => {
    expect(inline('order_id and unit_price, 2 * 3 * 4')).toEqual([{ kind: 'text', text: 'order_id and unit_price, 2 * 3 * 4' }])
  })
  it('stays quick on hostile input', () => {
    const started = performance.now()
    for (const text of ['['.repeat(8000), '**a'.repeat(3000), '`'.repeat(8000), '_a'.repeat(4000), '|'.repeat(4000) + '\n' + '|-'.repeat(4000)]) parseMarkdown(text)
    expect(performance.now() - started).toBeLessThan(1500)
  })
  it('is unfinished without falling over', () => {
    const whole = 'Up **12%** in [the run](/runs/1).\n\n```\ncode\n```\n| a | b |\n|---|---|\n| 1 | 2 |'
    for (let i = 0; i <= whole.length; i += 1) expect(() => parseMarkdown(whole.slice(0, i))).not.toThrow()
  })
  it('finds stand-ins and short names', () => {
    expect(pieces('value_1 beats value_12 in run:1a2b3c4d.').filter((p) => p.standIn).map((p) => p.part)).toEqual(['value_1', 'value_12', 'run:1a2b3c4d'])
    expect(spokenText('**value_1** is up.\n\n- one\n- two', { value_1: 'North' })).toBe('North is up. one. two')
  })
})

describe('a live answer', () => {
  it('adds words once and in order', () => {
    let m = applyEvent(message(), { seq: 4, type: 'text', data: { text: ' done' } })
    m = applyEvent(m, { seq: 4, type: 'text', data: { text: ' done' } })
    expect([m.content, m.last_seq]).toEqual(['Half done', 4])
    expect(applyEvent(m, { seq: 5, type: 'replace', data: { text: '' } }).content).toBe('')
  })
  it('updates a step in place', () => {
    const active = applyEvent(message(), { seq: 4, type: 'step', data: { id: 1, text: 'Looked', state: 'active' } })
    expect(applyEvent(active, { seq: 5, type: 'step', data: { id: 1, text: 'Looked', state: 'done' } }).steps).toEqual([{ id: 1, text: 'Looked', state: 'done' }])
  })
  it('does not lose words to an older read, and takes the stored answer at the end', () => {
    const shown = chat(message({ content: 'Half and more', last_seq: 9 }))
    expect(newest(shown, chat(message())).messages[0]!.content).toBe('Half and more')
    expect(newest(shown, chat(message({ status: 'complete', content: 'All', last_seq: 12 }))).messages[0]!.content).toBe('All')
  })
  it('knows what short names stand for', () => {
    const m = message({ sources: [{ kind: 'run', id: '1a2b3c4d-0000-0000-0000-000000000000', label: 'Results of orders.csv' }] })
    expect(namesIn([m], 'p')['run:1a2b3c4d']).toEqual({ label: 'Results of orders.csv', to: '/runs/1a2b3c4d-0000-0000-0000-000000000000' })
  })
  it('turns a choice into a focus and back', () => {
    for (const value of ['', 'run:abc', 'data:def']) expect(focusValue(focusOf(value))).toBe(value)
  })
})
