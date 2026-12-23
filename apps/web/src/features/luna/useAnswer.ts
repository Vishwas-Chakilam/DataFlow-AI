import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useReducer } from 'react'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import { nextLink } from '../run/events'
import { conversationKey, withDetails, withEvent, type Conversation, type MessageEvent } from './conversation'

const RETRY = 2000

/** Follows an answer while it is written. A dropped stream continues after the last event on screen. */
export function useAnswer(conversationId: string, messageId: string | undefined) {
  const client = useQueryClient()
  const [link, move] = useReducer(nextLink, { connection: 'connecting', failures: 0 })

  useEffect(() => {
    if (!messageId) return
    const key = conversationKey(conversationId)
    const shown = () => client.getQueryData<Conversation>(key)?.messages.find((m) => m.id === messageId)
    let source: EventSource | null = null
    let retry: ReturnType<typeof setTimeout> | undefined
    let live = true

    const details = () => {
      call(api.GET('/api/v1/messages/{message_id}', { params: { path: { message_id: messageId } } }))
        .then((fresh) => { if (live) client.setQueryData<Conversation>(key, (chat) => chat && withDetails(chat, fresh)) }, () => { /* the read at the end brings them */ })
    }
    const finish = () => {
      source?.close()
      void client.invalidateQueries({ queryKey: key })
      void client.invalidateQueries({ queryKey: ['conversations'] })
      void client.invalidateQueries({ queryKey: ['assistant'] })
    }
    const open = () => {
      source = new EventSource(`/api/v1/messages/${messageId}/events?after=${shown()?.last_seq ?? 0}`)
      source.onopen = () => move('open')
      source.onerror = () => {
        move('error')
        void client.invalidateQueries({ queryKey: key })
        if (source?.readyState === EventSource.CLOSED) {
          clearTimeout(retry)
          retry = setTimeout(open, RETRY)
          void client.invalidateQueries({ queryKey: queries.session().queryKey })
        }
      }
      source.addEventListener('luna', (message) => {
        const event = JSON.parse((message as globalThis.MessageEvent<string>).data) as MessageEvent
        client.setQueryData<Conversation>(key, (chat) => chat && withEvent(chat, messageId, event))
        if (event.type === 'answer' || event.type === 'proposal') details()
        if (event.type === 'end') finish()
      })
      source.addEventListener('end', finish)
      source.addEventListener('signed_out', () => { source?.close(); client.setQueryData(queries.session().queryKey, null) })
    }
    open()
    return () => { live = false; source?.close(); clearTimeout(retry) }
  }, [client, conversationId, messageId])

  return messageId !== undefined && (link.connection === 'reconnecting' || link.connection === 'polling')
}
