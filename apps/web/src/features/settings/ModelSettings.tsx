import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import type { components } from '../../api/schema'
import { ago, count, percent } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, ErrorNote, Field, Load, Note, Status } from '../../components/ui'
import { bodyOf, draftOf, EFFORT, modelState, needsTest, type Draft, type ModelPage } from './model'

const modelQuery = { queryKey: ['model-connection'], queryFn: () => call(api.GET('/api/v1/model-connection')) }
type SetupResult = components['schemas']['SetupResult']

/** Follows a request to the provider until it is answered. A model on a small computer can take minutes. */
async function outcome(started: Promise<{ request_id: string }>, signal: AbortSignal): Promise<SetupResult> {
  const { request_id } = await started
  for (;;) {
    const found = await call(api.GET('/api/v1/model-connection/requests/{request_id}', { params: { path: { request_id } }, signal }))
    if (found.done) return found
    await new Promise((resolve) => { setTimeout(resolve, 1000) })
    signal.throwIfAborted()
  }
}

export function ModelSettings() {
  const page = useQuery(modelQuery)
  const { hash } = useLocation()
  const section = useRef<HTMLElement>(null)
  useEffect(() => { if (hash === '#model') { section.current?.scrollIntoView({ block: 'start' }); section.current?.focus({ preventScroll: true }) } }, [hash])
  return (
    <section className="section set-section" id="model" ref={section} tabIndex={-1} aria-labelledby="model-title">
      <header>
        <h2 id="model-title">Model</h2>
        <p className="hint">Luna answers questions with a language model that you choose. Nothing is sent until you switch it on.</p>
      </header>
      <Load query={page}>{(data) => <ModelForm page={data} />}</Load>
    </section>
  )
}

function ModelForm({ page }: { page: ModelPage }) {
  const client = useQueryClient()
  const { connection, providers } = page
  // What the form was filled from. Saving names this revision, so a colleague's change is never overwritten unseen.
  const [base, setBase] = useState(page)
  const [draft, setDraft] = useState<Draft>(() => draftOf(page))
  const [removing, setRemoving] = useState(false)
  const { data: found } = useQuery<string[]>({ queryKey: ['model-names', connection?.provider, connection?.address], enabled: false, queryFn: () => [] })
  const waiting = useRef<AbortController | null>(null)
  useEffect(() => () => waiting.current?.abort(), [])

  const provider = providers.find((p) => p.provider === draft.provider)!
  const samePlace = connection?.provider === draft.provider && (provider.address !== null || connection?.address === draft.address)
  const dirty = JSON.stringify(draft) !== JSON.stringify(draftOf(base))
  const set = (change: Partial<Draft>) => setDraft({ ...draft, ...change })
  const show = (next: ModelPage) => { client.setQueryData(modelQuery.queryKey, next); setBase(next); setDraft(draftOf(next)); void client.invalidateQueries({ queryKey: ['assistant'] }) }
  const store = async () => {
    if (!dirty && connection) return
    show(await call(api.PUT('/api/v1/model-connection', { body: bodyOf(draft, base.connection?.revision ?? null) })))
  }

  const save = useMutation({ mutationFn: store })
  const find = useMutation({
    mutationFn: async () => {
      await store()
      return outcome(call(api.POST('/api/v1/model-connection/models')), (waiting.current = new AbortController()).signal)
    },
    onSuccess: (result) => {
      const saved = client.getQueryData<ModelPage>(modelQuery.queryKey)?.connection
      client.setQueryData(['model-names', saved?.provider, saved?.address], result.models ?? [])
    },
  })
  const test = useMutation({
    mutationFn: async () => {
      await store()
      return outcome(call(api.POST('/api/v1/model-connection/test')), (waiting.current = new AbortController()).signal)
    },
    onSettled: () => client.invalidateQueries({ queryKey: modelQuery.queryKey }),
  })
  const enable = useMutation({ mutationFn: (enabled: boolean) => call(api.PUT('/api/v1/model-connection/enabled', { body: { enabled } })), onSuccess: show })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/model-connection')),
    onSuccess: async () => { setRemoving(false); show(await client.fetchQuery(modelQuery)) },
  })
  const busy = save.isPending || find.isPending || test.isPending || enable.isPending
  const error = save.error ?? find.error ?? test.error
  const fields = fieldErrors(error)
  const outside = draft.provider !== 'compatible'
  const names = samePlace && found?.length ? (draft.model && !found.includes(draft.model) ? [draft.model, ...found] : found) : null
  const problem = connection?.test_result && !connection.test_result.passed ? connection.test_result : null
  const listed = find.data

  return (
    <div className="set-model">
      <Status label={modelState(page)} />
      {!page.running && <Note tone="attention" icon="alert">The service that reaches the model is not running, so nothing can be tested or answered. Whoever runs DataFlowAI can start it.</Note>}
      {outside && !page.outside_allowed && <Note tone="attention" icon="lock">Your organization’s rules do not allow an outside provider. Change this under “Change name and rules” below, or use a server of your own.</Note>}
      <form className="stack" onSubmit={(e) => { e.preventDefault(); save.mutate() }}>
        <fieldset disabled={busy}>
          <legend className="sr-only">Connection</legend>
          <div className="grid-2">
            <Field label="Provider">
              {(props) => (
                <select {...props} value={draft.provider} onChange={(e) => { const next = providers.find((p) => p.provider === e.target.value)!; setDraft({ ...draft, provider: next.provider, address: '', key: '', model: '', effort: '', approved: false }) }}>
                  {providers.map((p) => <option key={p.provider} value={p.provider}>{p.label}</option>)}
                </select>
              )}
            </Field>
            {provider.address === null
              ? <Field label="Address" error={fields.address} hint={<>For example <code className="wrap">{provider.example}</code></>}>{(props) => <input {...props} type="url" inputMode="url" required maxLength={500} autoComplete="off" spellCheck={false} value={draft.address} onChange={(e) => set({ address: e.target.value })} />}</Field>
              : <div className="field"><span className="legend">Address</span><p className="hint">Fixed by the provider: <span className="wrap">{provider.address}</span></p></div>}
          </div>
          <Field label="API key" optional={!provider.needs_key} error={fields.key}
            hint={connection?.has_key && samePlace ? 'A key is stored. It cannot be shown again. Enter a new one to replace it.' : 'Stored encrypted, and never shown again.'}>
            {(props) => <input {...props} type="password" autoComplete="new-password" maxLength={1000} required={provider.needs_key && !(connection?.has_key && samePlace)} value={draft.key} onChange={(e) => set({ key: e.target.value })} />}
          </Field>
          {!outside && (
            <label className="check-row">
              <input type="checkbox" checked={draft.approved} onChange={(e) => set({ approved: e.target.checked })} />
              <span>This server is on our own network, and I approve sending questions to it. <span className="hint">Needed for a private address, including the computer that runs DataFlowAI.</span></span>
            </label>
          )}
          <Field label={draft.provider === 'azure' ? 'Deployment name' : 'Model'} error={fields.model}
            hint={draft.provider === 'azure' ? 'The name your deployment has in Azure.' : names ? `${count(names.length)} offered by your provider.` : 'Choose from the provider’s own list, or enter the exact name.'}>
            {(props) => (
              <span className="set-pick">
                {names
                  ? <select {...props} value={draft.model} onChange={(e) => set({ model: e.target.value })}><option value="">Choose a model</option>{names.map((n) => <option key={n} value={n}>{n}</option>)}</select>
                  : <input {...props} maxLength={200} autoComplete="off" spellCheck={false} value={draft.model} onChange={(e) => set({ model: e.target.value })} />}
                {provider.lists_models && <button type="button" className="btn" disabled={!page.running} onClick={(e) => { if (e.currentTarget.form?.reportValidity()) find.mutate() }}>{find.isPending ? 'Asking the provider' : names ? 'Refresh the list' : 'Find models'}</button>}
              </span>
            )}
          </Field>
          {listed?.problem && <Note tone="attention" icon="alert">{listed.problem}{listed.detail && <p className="hint wrap">The provider said: {listed.detail}</p>}</Note>}
          {listed && !listed.problem && !listed.models?.length && <Note>This provider returned no list of models. Enter the exact name instead.</Note>}
          <Field label="Thinking" hint="More thinking can give better answers. It also takes longer and uses more tokens. Not every model has these levels." error={fields.effort}>
            {(props) => (
              <select {...props} value={draft.effort} onChange={(e) => set({ effort: e.target.value as Draft['effort'] })}>
                <option value="">Leave it to the model</option>
                {provider.efforts.map((e) => <option key={e} value={e}>{EFFORT[e]}</option>)}
              </select>
            )}
          </Field>
        </fieldset>
        <fieldset disabled={busy}>
          <legend className="sr-only">Use and limits</legend>
          <label className="check-row">
            <input type="checkbox" checked={draft.categories} onChange={(e) => set({ categories: e.target.checked })} />
            <span>Send category names, such as a region or a status. <span className="hint">Without this, Luna sees a stand-in such as value_3 and your browser shows the word. Columns marked private are never sent.</span></span>
          </label>
          <label className="check-row">
            <input type="checkbox" checked={draft.planning} onChange={(e) => set({ planning: e.target.checked })} />
            <span>Also use it to plan new runs. <span className="hint">If it fails, the built-in rules plan the run. The run page says which was used.</span></span>
          </label>
          <div className="grid-2">
            <Field label="Questions for each person, per day" error={fields.daily_questions}>{(props) => <input {...props} type="number" required min={1} max={100000} value={draft.questions} onChange={(e) => set({ questions: e.target.value })} />}</Field>
            <Field label="Tokens for the organization, per month" error={fields.monthly_tokens} hint={connection ? `${count(page.tokens_this_month)} used this month, ${percent(page.tokens_this_month, connection.monthly_tokens)} of the limit` : 'A token is about three quarters of a word.'}>
              {(props) => <input {...props} type="number" required min={1000} max={100000000000} value={draft.tokens} onChange={(e) => set({ tokens: e.target.value })} />}
            </Field>
          </div>
        </fieldset>
        {error && Object.keys(fields).length === 0 && <ErrorNote error={error} />}
        {test.isPending && <p className="status tone-active" role="status"><Icon name="ring" size={16} />Asking the model to use a tool. A model on your own computer can take a few minutes.</p>}
        {!test.isPending && problem && <Note tone="attention" icon="alert">{problem.problem}{problem.detail && <p className="hint wrap">The provider said: {problem.detail}</p>}</Note>}
        {!test.isPending && connection?.tested && connection.test_result && !dirty && (
          <Note tone="good" icon="done">The test passed{connection.tested_at && ` ${ago(connection.tested_at)}`}. {connection.model} used a tool and answered in {connection.test_result.seconds} seconds.</Note>
        )}
        <div className="actions">
          <button type="button" className={`btn${needsTest(page, dirty) ? ' primary' : ''}`} disabled={busy || !page.running || !draft.model} onClick={(e) => { if (e.currentTarget.form?.reportValidity()) test.mutate() }}>{dirty ? 'Save and test' : 'Test'}</button>
          {connection?.tested && !dirty && <button type="button" className={`btn${connection.enabled ? '' : ' primary'}`} disabled={busy} onClick={() => enable.mutate(!connection.enabled)}>{connection.enabled ? 'Switch off' : 'Switch on for everyone'}</button>}
          {dirty && <button type="submit" className="btn" disabled={busy}>Save</button>}
          {connection && <button type="button" className="btn quiet danger" disabled={busy} onClick={() => setRemoving(true)}>Remove</button>}
        </div>
        {enable.isError && <ErrorNote error={enable.error} />}
      </form>
      <div className="set-sent">
        <div><h3>Sent to the model</h3><ul>{page.sent.map((s) => <li key={s}><Icon name="arrow" size={15} />{s}</li>)}</ul></div>
        <div><h3>Never sent</h3><ul>{page.never_sent.map((s) => <li key={s}><Icon name="lock" size={15} />{s}</li>)}</ul></div>
      </div>
      {removing && (
        <Dialog title="Remove the model?" onClose={() => setRemoving(false)}>
          <p>Luna stops answering for everyone, and the stored key is deleted. Conversations stay.</p>
          {remove.isError && <ErrorNote error={remove.error} />}
          <div className="actions">
            <button type="button" className="btn danger primary" disabled={remove.isPending} onClick={() => remove.mutate()}>Remove</button>
            <button type="button" className="btn quiet" onClick={() => setRemoving(false)}>Keep it</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
