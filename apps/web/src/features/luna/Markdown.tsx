import { Fragment, useMemo, type ReactNode } from 'react'
import { Link } from 'react-router'
import { parseMarkdown, pieces, type Block, type Inline } from './answerText'

export interface Names {
  /** The category behind each stand-in, such as value_3. */
  words: Record<string, string>
  /** What a short name such as run:1a2b3c4d stands for. */
  things: Record<string, { label: string; to: string }>
}

function Text({ text, names }: { text: string; names: Names }) {
  return pieces(text).map(({ part, standIn }, i) => {
    if (!standIn) return part
    const thing = names.things[part]
    if (thing) return <Link key={i} to={thing.to}>{thing.label}</Link>
    return part in names.words ? <span key={i} className="wrap">{names.words[part]}</span> : part
  })
}

function Words({ nodes, names }: { nodes: Inline[]; names: Names }): ReactNode {
  return nodes.map((n, i) => {
    switch (n.kind) {
      case 'text': return <Text key={i} text={n.text} names={names} />
      case 'code': return n.text in names.words || n.text in names.things ? <Text key={i} text={n.text} names={names} /> : <code key={i}>{n.text}</code>
      case 'strong': return <strong key={i}><Words nodes={n.children} names={names} /></strong>
      case 'em': return <em key={i}><Words nodes={n.children} names={names} /></em>
      case 'link': return <Link key={i} to={n.to}><Words nodes={n.children} names={names} /></Link>
    }
  })
}

function Part({ block, names }: { block: Block; names: Names }) {
  switch (block.kind) {
    case 'paragraph': return <p><Words nodes={block.children} names={names} /></p>
    case 'heading': return <h3><Words nodes={block.children} names={names} /></h3>
    case 'code': return <pre tabIndex={0}>{block.text}</pre>
    case 'list': {
      const items = block.items.map((item, i) => <li key={i}><Words nodes={item} names={names} /></li>)
      return block.ordered ? <ol start={block.start}>{items}</ol> : <ul>{items}</ul>
    }
    case 'table': return (
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Table in the answer">
        <table>
          <thead><tr>{block.head.map((c, i) => <th key={i} scope="col"><Words nodes={c} names={names} /></th>)}</tr></thead>
          <tbody>{block.rows.map((r, i) => <tr key={i}>{r.map((c, n) => <td key={n}><Words nodes={c} names={names} /></td>)}</tr>)}</tbody>
        </table>
      </div>
    )
  }
}

/** Draws an answer. Everything becomes text or a link inside the app; nothing is inserted as HTML. */
export function Markdown({ source, names }: { source: string; names: Names }) {
  const blocks = useMemo(() => parseMarkdown(source), [source])
  return <div className="luna-text">{blocks.map((block, i) => <Fragment key={i}><Part block={block} names={names} /></Fragment>)}</div>
}
