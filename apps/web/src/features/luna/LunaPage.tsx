import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { api, call } from '../../api/client'
import { ApiError } from '../../api/errors'
import { queries } from '../../api/queries'
import { useCurrentProject, useSession } from '../../app/session'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Skeleton } from '../../components/ui'
import { canEdit } from '../../components/words'
import { useUpload } from '../data/useUpload'
import { Composer } from './Composer'
import { conversationKey, lunaQueries, namesIn, openAnswer, type Conversation, type Focus } from './conversation'
import { ConversationList } from './ConversationList'
import { spokenText } from './answerText'
import type { Names } from './Markdown'
import { MessageItem } from './MessageItem'
import { useAnswer } from './useAnswer'
import './luna.css'

export function LunaPage() {
  const { conversationId } = useParams()
  const chat = useQuery({ ...lunaQueries.conversation(conversationId ?? ''), enabled: Boolean(conversationId) })
  const projects = useQuery(queries.projects())
  const project = useCurrentProject(chat.data?.project_id)
  if (conversationId && !chat.data) {
    return (
      <div className="page">
        <title>Ask Luna · DataFlowAI</title>
        {chat.error instanceof ApiError && [404, 422].includes(chat.error.status)
          ? <Empty icon="search" title="This conversation does not exist" action={<Link className="btn primary" to="/ask">Ask something new</Link>}>It was deleted, or it belongs to someone else. Only the person who had a conversation can open it.</Empty>
          : chat.error ? <ErrorNote error={chat.error} retry={() => void chat.refetch()} /> : <Skeleton rows={5} />}
      </div>
    )
  }
  if (!project) {
    return (
      <div className="page">
        <title>Ask Luna · DataFlowAI</title>
        {projects.isPending ? <Skeleton rows={5} /> : projects.error ? <ErrorNote error={projects.error} retry={() => void projects.refetch()} />
          : <Empty icon="data" title="Luna needs a project to work in" action={<Link className="btn primary" to="/">Start with a project</Link>}>A project keeps files and the runs made from them together.</Empty>}
      </div>
    )
  }
  return <Workspace key={project.id} projectId={project.id} projectName={project.name} chat={conversationId ? chat.data : undefined} />
}

function Workspace({ projectId, projectName, chat }: { projectId: string; projectName: string; chat: Conversation | undefined }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const { role, display_name: person } = useSession()
  const [params, setParams] = useSearchParams()
  const [listing, setListing] = useState(false)
  const [over, setOver] = useState(false)
  const status = useQuery(lunaQueries.status())
  const conversations = useQuery(lunaQueries.conversations(projectId))

  // A link such as /ask?run=… starts with that run. Later, the last question's focus is kept.
  const [focus, setFocus] = useState<{ for: string | undefined; value: Focus }>({ for: undefined, value: {} })
  const linked: Focus = params.get('run') ? { run_id: params.get('run')! } : params.get('data') ? { dataset_version_id: params.get('data')! } : {}
  const about = focus.for === (chat?.id ?? 'new') ? focus.value : chat ? chat.messages.at(-1)?.focus ?? {} : linked
  const choose = (value: Focus) => {
    setFocus({ for: chat?.id ?? 'new', value })
    if (!chat && params.size) setParams({}, { replace: true })
  }

  const upload = useUpload(projectId, (version) => choose({ dataset_version_id: version.id }))
  const answer = openAnswer(chat)
  const reconnecting = useAnswer(chat?.id ?? '', answer?.id)
  const keep = (next: Conversation) => {
    client.setQueryData(conversationKey(next.id), next)
    void client.invalidateQueries({ queryKey: ['conversations', projectId] })
  }
  const ask = useMutation({
    mutationFn: ({ text, focus: at }: { text: string; focus: Focus }) => chat
      ? call(api.POST('/api/v1/conversations/{conversation_id}/messages', { params: { path: { conversation_id: chat.id } }, body: { text, focus: at } }))
      : call(api.POST('/api/v1/projects/{project_id}/conversations', { params: { path: { project_id: projectId } }, body: { text, focus: at } })),
    onSuccess: async (next) => {
      keep(next)
      stick.current = true
      if (!chat) await navigate(`/ask/${next.id}`)
    },
  })
  const stop = useMutation({ mutationFn: (id: string) => call(api.POST('/api/v1/messages/{message_id}/stop', { params: { path: { message_id: id } } })) })
  const retry = useMutation({ mutationFn: (id: string) => call(api.POST('/api/v1/messages/{message_id}/retry', { params: { path: { message_id: id } } })), onSuccess: keep })
  const send = (text: string, at: Focus = about) => ask.mutateAsync({ text, focus: at }).then(() => true, () => false)

  const names = useMemo<Names>(() => ({ words: chat?.words ?? {}, things: namesIn(chat?.messages ?? [], projectId) }), [chat, projectId])
  const spoken = useSpoken(chat, names)
  const stick = useRef(true)
  const end = useStickToEnd(stick, chat)
  const title = chat?.title ?? 'Ask Luna'
  const available = status.data?.available ?? false

  return (
    <div className={`luna${over ? ' is-over' : ''}`}
      onDragOver={(e) => { if (canEdit(role) && e.dataTransfer.types.includes('Files')) { e.preventDefault(); setOver(true) } }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false) }}
      onDrop={(e) => { if (!canEdit(role)) return; e.preventDefault(); setOver(false); upload.choose(e.dataTransfer.files) }}>
      <title>{`${title} · DataFlowAI`}</title>
      <aside className="luna-aside" aria-label="Conversations">
        <Link className="btn" to="/ask" onClick={() => setFocus({ for: undefined, value: {} })}><Icon name="plus" size={16} />New conversation</Link>
        <ConversationList query={conversations} current={chat?.id} projectId={projectId} />
      </aside>
      <div className="luna-main">
        <header className="luna-head">
          <h1>{title}</h1>
          <div className="actions luna-narrow">
            <button type="button" className="btn small" onClick={() => setListing(true)}>Conversations</button>
            {chat && <Link className="btn small icon-only" to="/ask" aria-label="New conversation" title="New conversation"><Icon name="plus" size={16} /></Link>}
          </div>
        </header>
        {chat ? (
          <ol className="luna-messages">
            {chat.messages.map((m, i) => (
              <MessageItem key={m.id} message={m} chat={chat} names={names} reconnecting={reconnecting}
                retry={i === chat.messages.length - 1 && available && !retry.isPending ? () => retry.mutate(m.id) : undefined} />
            ))}
          </ol>
        ) : <Welcome person={person} projectId={projectId} projectName={projectName} focus={about} ready={available} busy={ask.isPending} send={send} />}
        <div ref={end} className="luna-end" />
        <div className="luna-foot">
          {status.data && !available && <NotReady reason={status.data.reason} canConnect={status.data.can_connect} />}
          {status.error ? <ErrorNote error={status.error} retry={() => void status.refetch()} /> : null}
          <Composer key={chat?.id ?? 'new'} projectId={projectId} focus={about} setFocus={choose} upload={upload} send={send} disabled={!available} answering={Boolean(answer)}
            stop={answer ? () => stop.mutate(answer.id) : undefined} error={ask.error ?? retry.error ?? stop.error} clearError={() => { ask.reset(); retry.reset(); stop.reset() }} />
          <p className="hint">Luna can be wrong. Check the results it links to before you decide something important.</p>
        </div>
      </div>
      <p className="sr-only" aria-live="polite">{spoken}</p>
      {listing && <Dialog title="Conversations" sheet onClose={() => setListing(false)}><div onClick={(e) => { if ((e.target as Element).closest('a')) setListing(false) }}><ConversationList query={conversations} current={chat?.id} projectId={projectId} /></div></Dialog>}
    </div>
  )
}

function NotReady({ reason, canConnect }: { reason?: string | null; canConnect: boolean }) {
  return (
    <div className="note tone-attention" role="status">
      <Icon name="info" />
      <div>
        <p>{reason}</p>
        {canConnect && <p className="hint">You choose the provider and the model. Settings also shows what is sent to it and what never is.</p>}
      </div>
      {canConnect && <Link className="btn small" to="/settings#model">Open model settings</Link>}
    </div>
  )
}

function Welcome({ person, projectId, projectName, focus, ready, busy, send }: {
  person: string; projectId: string; projectName: string; focus: Focus; ready: boolean; busy: boolean; send: (text: string, focus: Focus) => Promise<boolean>
}) {
  const { role } = useSession()
  const { data: suggestions } = useQuery(lunaQueries.suggestions(projectId, focus))
  const { data: datasets } = useQuery(queries.datasets(projectId))
  const empty = datasets !== undefined && !datasets.some((d) => d.status !== 'deleted')
  return (
    <section className="luna-welcome">
      <h2>Hello {person.split(' ')[0]}. What do you want to know?</h2>
      <p className="lead">
        {empty
          ? canEdit(role) ? 'Add a file to begin: drop it here, or use the plus button below.' : `There is no data in ${projectName} yet. An analyst can add the first file.`
          : `Ask about the files and results in ${projectName}. Luna looks them up, shows what it used, and asks before it starts or changes anything.`}
      </p>
      {suggestions && suggestions.length > 0 && (
        <ul className="luna-suggestions" aria-label="Questions to start with">
          {suggestions.map((s) => <li key={s.text}><button type="button" disabled={!ready || busy} onClick={() => void send(s.text, s.focus)}><span>{s.text}</span><Icon name="arrow" size={16} /></button></li>)}
        </ul>
      )}
    </section>
  )
}

/** Says each finished step and then the whole answer once, never the words as they arrive. */
function useSpoken(chat: Conversation | undefined, names: Names): string {
  const last = chat?.messages.at(-1)
  const answer = last?.author === 'luna' ? last : undefined
  const [heard, setHeard] = useState<string>()
  const open = openAnswer(chat)?.id
  if (open && open !== heard) setHeard(open)
  if (!answer) return ''
  if (open) return answer.steps.at(-1)?.text ?? 'Luna is thinking'
  // An old conversation that was only opened is not read out.
  if (heard !== answer.id) return ''
  if (answer.status !== 'complete') return answer.error_message ?? 'The answer stopped.'
  return `Luna answered: ${spokenText(answer.content, names.words)}${answer.proposals.length ? ' There is a suggestion for you to confirm.' : ''}`
}

/** Keeps the newest words in view, unless the person has scrolled up to read. */
function useStickToEnd(stick: React.RefObject<boolean>, chat: Conversation | undefined) {
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => { stick.current = entry?.isIntersecting ?? true }, { rootMargin: '0px 0px 80px 0px' })
    observer.observe(end.current!)
    return () => observer.disconnect()
  }, [stick])
  useEffect(() => { if (chat && stick.current) end.current?.scrollIntoView({ block: 'end' }) }, [chat, stick])
  return end
}
