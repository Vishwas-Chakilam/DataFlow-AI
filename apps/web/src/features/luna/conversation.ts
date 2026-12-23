import { queryOptions } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import type { components } from '../../api/schema'

type Schemas = components['schemas']
export type Conversation = Schemas['ConversationView']
export type Message = Schemas['MessageView']
export type MessageEvent = Schemas['MessageEvent']
export type AnswerData = Schemas['Answer']
export type AnswerView = Schemas['AnswerView']
export type Proposal = Schemas['ProposalView']
export type Focus = Schemas['Focus']
export type Source = Schemas['Source']
export type Step = Schemas['Step']
export type Suggestion = Schemas['Suggestion']
export type AssistantStatus = Schemas['AssistantStatus']

export const isOpen = (message: Pick<Message, 'status'>) => message.status === 'waiting' || message.status === 'answering'

/** The answer that is being written, if there is one. Only the last message can be. */
export const openAnswer = (chat: Conversation | undefined) => {
  const last = chat?.messages.at(-1)
  return last && isOpen(last) ? last : undefined
}

/** Apply one live event to an answer. An event that is already part of it changes nothing. */
export function applyEvent(message: Message, event: MessageEvent): Message {
  if (event.seq <= message.last_seq) return message
  const next: Message = { ...message, last_seq: event.seq, status: message.status === 'waiting' ? 'answering' : message.status }
  const { data } = event
  switch (event.type) {
    case 'text': return { ...next, content: message.content + String(data.text) }
    case 'replace': return { ...next, content: String(data.text) }
    case 'step': {
      const step = data as unknown as Step
      return { ...next, steps: [...message.steps.filter((s) => s.id !== step.id), step].sort((a, b) => a.id - b.id) }
    }
    case 'source': return { ...next, sources: [...message.sources, data as unknown as Source] }
    case 'memory': return { ...next, memories: [...message.memories, data as unknown as Message['memories'][number]] }
    default: return next // tables and cards are read from the server; the end is too
  }
}

const update = (chat: Conversation, id: string, change: (message: Message) => Message): Conversation =>
  ({ ...chat, messages: chat.messages.map((m) => (m.id === id ? change(m) : m)) })

export const withEvent = (chat: Conversation, id: string, event: MessageEvent) => update(chat, id, (m) => applyEvent(m, event))

/** Tables and cards of a fresh read. The text stays as it is on screen, because the stream may be further. */
export const withDetails = (chat: Conversation, fresh: Message) =>
  update(chat, fresh.id, (m) => ({ ...m, answers: fresh.answers, proposals: fresh.proposals }))

/** A read that started before the last event must not take words back off the screen. */
export function newest(shown: Conversation | undefined, fresh: Conversation): Conversation {
  if (shown?.id !== fresh.id) return fresh
  return { ...fresh, messages: fresh.messages.map((m) => {
    const known = shown.messages.find((s) => s.id === m.id)
    return known && isOpen(m) && known.last_seq > m.last_seq ? { ...known, answers: m.answers, proposals: m.proposals } : m
  }) }
}

export const NO_FOCUS: Focus = {}
export const focusValue = (focus: Focus) => (focus.run_id ? `run:${focus.run_id}` : focus.dataset_version_id ? `data:${focus.dataset_version_id}` : '')
export function focusOf(value: string): Focus {
  const [kind, id] = value.split(':')
  return kind === 'run' && id ? { run_id: id } : kind === 'data' && id ? { dataset_version_id: id } : NO_FOCUS
}

/** Where a source can be checked. A table Luna worked out is in the answer itself. */
export function sourceLink(source: Source, projectId: string): string {
  switch (source.kind) {
    case 'run': return `/runs/${source.id}`
    case 'question': return `#answer-${source.id}`
    case 'workflow': return `/workflows/${source.id}`
    case 'dataset': return `/projects/${projectId}`
  }
}

/** What a short name such as run:1a2b3c4d in an answer stands for. */
export function namesIn(messages: Message[], projectId: string): Record<string, { label: string; to: string }> {
  const kinds = { dataset: 'data', run: 'run', workflow: 'workflow' } as const
  return Object.fromEntries(messages.flatMap((m) => m.sources).flatMap((s) => s.kind === 'question' ? [] : [[`${kinds[s.kind]}:${s.id.slice(0, 8)}`, { label: s.label, to: sourceLink(s, projectId) }]]))
}

export const conversationKey = (id: string) => ['conversation', id] as const

export const lunaQueries = {
  status: () => queryOptions({ queryKey: ['assistant'], queryFn: () => call(api.GET('/api/v1/assistant')), refetchInterval: (q) => (q.state.data?.available ? 60_000 : 10_000) }),
  conversations: (projectId: string) => queryOptions({
    queryKey: ['conversations', projectId],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/conversations', { params: { path: { project_id: projectId } } })),
  }),
  conversation: (id: string) => queryOptions({
    queryKey: conversationKey(id),
    queryFn: () => call(api.GET('/api/v1/conversations/{conversation_id}', { params: { path: { conversation_id: id } } })),
    structuralSharing: (shown, fresh) => newest(shown as Conversation | undefined, fresh as Conversation),
  }),
  suggestions: (projectId: string, focus: Focus) => queryOptions({
    queryKey: ['suggested-questions', projectId, focus],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/suggested-questions', {
      params: { path: { project_id: projectId }, query: { run_id: focus.run_id ?? undefined, dataset_version_id: focus.dataset_version_id ?? undefined } },
    })),
  }),
}
