/**
 * The small part of Markdown an answer needs, read into a tree that React draws as text.
 * There is no way to write HTML, load an image or leave the app: whatever is not known here stays plain text.
 */
export type Inline =
  | { kind: 'text' | 'code'; text: string }
  | { kind: 'strong' | 'em'; children: Inline[] }
  | { kind: 'link'; to: string; children: Inline[] }
export type Block =
  | { kind: 'paragraph' | 'heading'; children: Inline[] }
  | { kind: 'list'; ordered: boolean; start: number; items: Inline[][] }
  | { kind: 'code'; text: string }
  | { kind: 'table'; head: Inline[][]; rows: Inline[][][] }

/** A path of this app. `//host`, `/\host` and anything with a scheme lead elsewhere and are refused. */
export const insideApp = (address: string) => /^\/(?![/\\])[\w\-./?=&#%]*$/.test(address)

const TOKEN = /(`+)([\s\S]*?[^`])\1(?!`)|!?\[([^\]\n]{0,300})\]\(([^)\s]{0,500})[^)\n]{0,200}\)|(\*\*|__)(?=\S)([\s\S]{0,2000}?\S)\5|(?<![\w*])([*_])(?=\S)([^*_\n]{0,500}?\S)\7(?![\w*])/

export function inline(source: string, depth = 0): Inline[] {
  const found: Inline[] = []
  let rest = source
  const text = (value: string) => { if (value) found.push({ kind: 'text', text: value.replace(/\\([\\`*_[\]()#+\-.!|])/g, '$1') }) }
  while (rest) {
    const match = depth < 4 ? TOKEN.exec(rest) : null
    if (!match) { text(rest); break }
    text(rest.slice(0, match.index))
    const [whole, , code, label, address, , strong, , em] = match
    if (code !== undefined) found.push({ kind: 'code', text: code.trim() })
    else if (label !== undefined) {
      const children = inline(label, depth + 1)
      if (whole.startsWith('!') || !insideApp(address ?? '')) found.push(...children)
      else found.push({ kind: 'link', to: address!, children })
    } else if (strong !== undefined) found.push({ kind: 'strong', children: inline(strong, depth + 1) })
    else found.push({ kind: 'em', children: inline(em!, depth + 1) })
    rest = rest.slice(match.index + whole.length)
  }
  return found
}

const ITEM = /^\s{0,8}(?:([-*+])|(\d{1,4})[.)])\s+(.*)$/
const cells = (line: string) => line.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map((c) => inline(c.trim().replaceAll('\\|', '|')))
const isRule = (line: string | undefined) => line !== undefined && line.includes('-') && /^\s*\|?(\s*:?-+:?\s*\|)*\s*:?-+:?\s*\|?\s*$/.test(line)

export function parseMarkdown(source: string): Block[] {
  const lines = source.replaceAll('\r', '').split('\n')
  const blocks: Block[] = []
  let words: string[] = []
  const flush = () => {
    if (words.length) blocks.push({ kind: 'paragraph', children: inline(words.join('\n').trim()) })
    words = []
  }
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]!
    const item = ITEM.exec(line)
    if (/^\s*```/.test(line)) {
      flush()
      const body: string[] = []
      while (++i < lines.length && !/^\s*```\s*$/.test(lines[i]!)) body.push(lines[i]!)
      blocks.push({ kind: 'code', text: body.join('\n') })
    } else if (line.includes('|') && isRule(lines[i + 1]) && cells(line).length === cells(lines[i + 1]!).length) {
      flush()
      const head = cells(line)
      const rows: Inline[][][] = []
      i += 1
      while (lines[i + 1]?.includes('|')) { i += 1; const row = cells(lines[i]!); rows.push(head.map((_, n) => row[n] ?? [])) }
      blocks.push({ kind: 'table', head, rows })
    } else if (/^\s{0,3}#{1,6}\s+\S/.test(line)) {
      flush()
      blocks.push({ kind: 'heading', children: inline(line.replace(/^\s{0,3}#{1,6}\s+/, '').replace(/\s+#+\s*$/, '')) })
    } else if (item) {
      flush()
      const ordered = item[2] !== undefined
      const last = blocks.at(-1)
      if (last?.kind === 'list' && last.ordered === ordered) last.items.push(inline(item[3]!))
      else blocks.push({ kind: 'list', ordered, start: ordered ? Number(item[2]) : 1, items: [inline(item[3]!)] })
    } else if (!line.trim()) flush()
    else if (!/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) words.push(line)
  }
  flush()
  return blocks
}

const STAND_IN = /\b(value_\d{1,6}|(?:data|run|workflow):[0-9a-f]{8})\b/g

/** Cuts a text at every stand-in, so that the word behind each one can be put in its place. */
export const pieces = (text: string) => text.split(STAND_IN).map((part, i) => ({ part, standIn: i % 2 === 1 }))

/** What a screen reader hears when an answer is ready: its words without the marks. */
export function spokenText(source: string, words: Record<string, string>): string {
  const plain = (nodes: Inline[]): string => nodes.map((n) => ('children' in n ? plain(n.children) : n.text)).join('')
  const text = parseMarkdown(source).map((b) => b.kind === 'list' ? b.items.map(plain).join('. ') : b.kind === 'table' ? 'A table follows in the answer.' : b.kind === 'code' ? b.text : plain(b.children)).join(' ')
  return text.replace(STAND_IN, (name) => words[name] ?? '').replace(/\s+/g, ' ').trim()
}
