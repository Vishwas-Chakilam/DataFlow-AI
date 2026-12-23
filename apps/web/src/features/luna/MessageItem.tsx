import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { ErrorNote, Note } from '../../components/ui'
import { AnswerCard } from './AnswerCard'
import { conversationKey, isOpen, sourceLink, type Conversation, type Message, type Step } from './conversation'
import { Markdown, type Names } from './Markdown'
import { ProposalCard } from './ProposalCard'

const STEP = { active: { icon: 'ring', word: 'Working on it' }, done: { icon: 'check', word: 'Done' }, failed: { icon: 'alert', word: 'Did not work' } } as const

function Steps({ steps, open }: { steps: Step[]; open: boolean }) {
  if (steps.length === 0) return null
  const list = (
    <ol className="luna-steps">
      {steps.map((s) => {
        const state = STEP[s.state ?? 'active']
        return (
          <li key={s.id} className={`is-${s.state}`}>
            <span className={s.state === 'active' ? 'tone-active' : 'muted'}><Icon name={state.icon} size={15} /></span>
            <span>{s.text}<span className="sr-only">. {state.word}.</span>{s.detail && <span className="muted"> {s.detail}</span>}</span>
          </li>
        )
      })}
    </ol>
  )
  return open ? list : <details className="luna-done"><summary>{plural(steps.length, 'step')}</summary>{list}</details>
}

function Memory({ message, note, conversationId }: { message: Message; note: Message['memories'][number]; conversationId: string }) {
  const client = useQueryClient()
  const undo = useMutation({
    mutationFn: () => call(api.POST('/api/v1/messages/{message_id}/memories/{memory_id}/undo', { params: { path: { message_id: message.id, memory_id: note.id } } })),
    onSuccess: (next) => client.setQueryData<Conversation>(conversationKey(conversationId), (chat) => chat && { ...chat, messages: chat.messages.map((m) => (m.id === next.id ? next : m)) }),
  })
  return (
    <div className="luna-memory">
      <Icon name={note.undone ? 'undo' : 'check'} size={16} />
      <p>{note.undone ? <span className="muted">Luna forgot this: {note.text}</span> : <>Luna will remember: {note.text}</>}</p>
      {!note.undone && <button type="button" className="btn small quiet" disabled={undo.isPending} onClick={() => undo.mutate()}>Undo<span className="sr-only">: {note.text}</span></button>}
      {undo.isError && <ErrorNote error={undo.error} />}
    </div>
  )
}

export function MessageItem({ message, chat, names, retry, reconnecting }: { message: Message; chat: Conversation; names: Names; retry?: () => void; reconnecting: boolean }) {
  if (message.author === 'person') return <li className="luna-asked"><h2 className="sr-only">You asked</h2><p>{message.content}</p></li>
  const open = isOpen(message)
  const waiting = open && !message.content && !message.steps.some((s) => s.state === 'active')
  return (
    <li className="luna-said" aria-busy={open}>
      <h2 className="sr-only">Luna</h2>
      <Steps steps={message.steps} open={open} />
      {waiting && <p className="status tone-active"><Icon name="ring" size={16} />{message.steps.length ? 'Reading the results' : 'Thinking'}</p>}
      {message.content && <Markdown source={message.content} names={names} />}
      {reconnecting && open && <p className="hint">Reconnecting. Luna keeps working, and this page catches up by itself.</p>}
      {message.answers.map((a) => <AnswerCard key={a.id} answer={a} />)}
      {message.proposals.map((p) => <ProposalCard key={p.id} proposal={p} conversationId={chat.id} />)}
      {message.memories.map((n) => <Memory key={n.id} message={message} note={n} conversationId={chat.id} />)}
      {message.unverified.length > 0 && (
        <Note tone="attention" icon="alert">
          Check {message.unverified.length === 1 ? 'this figure' : 'these figures'} before you use {message.unverified.length === 1 ? 'it' : 'them'}: {message.unverified.join(', ')}. No result in this conversation contains {message.unverified.length === 1 ? 'it' : 'them'}.
        </Note>
      )}
      {message.status === 'removed' && <p className="muted">This answer used data that has been deleted, so it was removed.</p>}
      {(message.status === 'failed' || message.status === 'interrupted' || message.status === 'stopped') && (
        <Note tone={message.status === 'stopped' ? 'neutral' : 'attention'} icon={message.status === 'stopped' ? 'stop' : 'alert'}
          action={retry && <button type="button" className="btn small" onClick={retry}><Icon name="refresh" size={15} />Ask again</button>}>
          {message.status === 'stopped' ? 'You stopped this answer.' : message.error_message ?? 'Luna could not finish this answer.'}
        </Note>
      )}
      {!open && message.sources.length > 0 && (
        <div className="luna-sources">
          <h3>Based on</h3>
          <ul>
            {message.sources.map((s) => {
              const to = sourceLink(s, chat.project_id)
              const inside = <><Icon name={s.kind === 'question' ? 'table' : s.kind === 'dataset' ? 'data' : s.kind === 'workflow' ? 'workflow' : 'runs'} size={15} /><span>{s.label}</span></>
              return <li key={`${s.kind}${s.id}${s.detail}`}>{to.startsWith('#') ? <a href={to} title={s.detail ?? undefined}>{inside}</a> : <Link to={to} title={s.detail ?? undefined}>{inside}</Link>}</li>
            })}
          </ul>
        </div>
      )}
    </li>
  )
}
