import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import type { Connection, ConnectionList } from '../../api/types'
import { CopyBlock, Dialog, ErrorNote, Field, Note } from '../../components/ui'
import { grantFor, isLocal, KINDS, splitServer, type Kind } from './logic'

const TLS = [
  ['verify', 'Encrypted and checked (recommended)', 'The server proves who it is before the password is sent.'],
  ['unverified', 'Encrypted, not checked', 'Another server could pose as this one and receive the password.'],
  ['off', 'Not encrypted', 'Anyone on the way can read the password and the data.'],
] as const

/** Adds a connection, or changes one. The server is approved here too, as a separate, visible choice. */
export function ConnectionDialog({ connection, hosts, onClose }: { connection?: Connection; hosts: ConnectionList['hosts']; onClose: () => void }) {
  const client = useQueryClient()
  const [form, setForm] = useState({
    kind: connection?.kind ?? ('postgresql' as Kind), name: connection?.name ?? '', host: connection?.host ?? '', port: String(connection?.port ?? KINDS.postgresql.port),
    database: connection?.database ?? '', username: connection?.username ?? '', password: '', region: connection?.region ?? '', tls: connection?.tls ?? ('verify' as Connection['tls']),
    ca: '', dropCa: false, approved: false,
  })
  const set = (change: Partial<typeof form>) => setForm((now) => ({ ...now, ...change }))
  const kind = KINDS[form.kind]
  const needsLogin = form.kind !== 'web'
  const server = splitServer(form.host)
  const port = Number(form.port)
  const portOk = Number.isInteger(port) && port >= 1 && port <= 65535
  const local = isLocal(server.host)
  const known = hosts.some((h) => h.host === server.host && h.port === port)
  const moved = connection && (server.host !== connection.host || port !== connection.port || form.username !== connection.username || form.tls !== connection.tls || form.ca.trim() !== '' || form.dropCa)

  const save = useMutation({
    mutationFn: async () => {
      if (!known) await call(api.POST('/api/v1/connection-hosts', { body: { host: server.host, port } }))
      const body = {
        name: form.name.trim(), host: server.host, port, database: form.database.trim(), username: form.username.trim(), tls: form.tls, region: form.kind === 's3' ? form.region.trim() || null : null,
        ...((form.ca.trim() || form.dropCa) && { ca_pem: form.dropCa ? null : form.ca }),
      }
      return connection
        ? call(api.PUT('/api/v1/connections/{connection_id}', { params: { path: { connection_id: connection.id } }, body: { ...body, expected_revision: connection.revision, password: form.password || (needsLogin || form.username.trim() ? null : '') } }))
        : call(api.POST('/api/v1/connections', { body: { ...body, kind: form.kind, password: form.password } }))
    },
    onSuccess: async () => { onClose(); await client.invalidateQueries({ queryKey: ['connections'] }) },
    // An approval that went through stays, even when the connection itself was refused.
    onError: () => client.invalidateQueries({ queryKey: ['connections'] }),
  })
  const errors = fieldErrors(save.error)
  const complete = form.name.trim() && server.host && !local && portOk && form.database.trim() && (!needsLogin || form.username.trim())
    && (connection ? !moved || form.password || (!needsLogin && !form.username.trim()) : !needsLogin || form.password) && (known || form.approved)
  const grant = grantFor(form.kind, form.database.trim())

  return (
    <Dialog sheet title={connection ? `Edit ${connection.name}` : 'Add a connection'} onClose={onClose}>
      <form className="in-form" autoComplete="off" onSubmit={(e) => { e.preventDefault(); if (complete && !save.isPending) save.mutate() }}>
        {!connection && (
          <Field label="What do you want to connect?">
            {(props) => (
              <select {...props} value={form.kind} onChange={(e) => {
                const next = e.target.value as Kind
                set({ kind: next, port: String(KINDS[next].port), approved: false, database: next === 'web' ? '/' : form.database === '/' ? '' : form.database })
              }}>
                {(Object.keys(KINDS) as Kind[]).map((k) => <option key={k} value={k}>{KINDS[k].label}</option>)}
              </select>
            )}
          </Field>
        )}
        <Field label="Name" hint="How people in your organization will know it." error={errors.name}>
          {(props) => <input {...props} maxLength={120} value={form.name} placeholder="Shop database" onChange={(e) => set({ name: e.target.value })} />}
        </Field>
        <div className="in-server">
          <Field label="Server" error={errors.host ?? (local ? 'For a database on this computer, use host.docker.internal.' : undefined)}>
            {(props) => <input {...props} maxLength={400} spellCheck={false} autoCapitalize="none" value={form.host} placeholder={form.kind === 'web' ? 'api.example.com' : 'db.example.com'}
              onChange={(e) => set({ host: e.target.value, approved: false })}
              onBlur={() => set({ host: server.host, ...(server.port && { port: String(server.port) }) })} />}
          </Field>
          <Field label="Port" error={errors.port ?? (portOk ? undefined : 'From 1 to 65535.')}>
            {(props) => <input {...props} inputMode="numeric" maxLength={5} value={form.port} onChange={(e) => set({ port: e.target.value.trim(), approved: false })} />}
          </Field>
        </div>
        <Field label={kind.database} hint={kind.databaseHint} error={errors.database}>
          {(props) => <input {...props} maxLength={128} spellCheck={false} autoCapitalize="none" value={form.database} onChange={(e) => set({ database: e.target.value })} />}
        </Field>
        {form.kind === 's3' && (
          <Field label="Region" optional error={errors.region}>
            {(props) => <input {...props} maxLength={40} spellCheck={false} value={form.region} placeholder="eu-central-1" onChange={(e) => set({ region: e.target.value })} />}
          </Field>
        )}
        <Field label={kind.username} hint={kind.usernameHint} optional={!needsLogin} error={errors.username}>
          {(props) => <input {...props} maxLength={256} autoComplete="off" spellCheck={false} autoCapitalize="none" value={form.username} onChange={(e) => set({ username: e.target.value })} />}
        </Field>
        <Field label={kind.password} optional={!needsLogin}
          hint={connection ? (moved ? 'Enter it again, because the address, user or encryption changes.' : 'Leave this empty to keep the stored one.') : kind.passwordHint ?? 'Stored encrypted. Nobody can read it back, including you.'} error={errors.password}>
          {(props) => <input {...props} type="password" maxLength={4096} autoComplete="new-password" value={form.password} onChange={(e) => set({ password: e.target.value })} />}
        </Field>
        <Field label="Encryption on the way" hint={TLS.find(([value]) => value === form.tls)?.[2]} error={errors.tls}>
          {(props) => <select {...props} value={form.tls} onChange={(e) => set({ tls: e.target.value as Connection['tls'] })}>{TLS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select>}
        </Field>
        {form.tls === 'verify' && (
          <details>
            <summary>The server uses a certificate from a private authority</summary>
            {connection?.has_ca && <label className="check-row"><input type="checkbox" checked={form.dropCa} onChange={(e) => set({ dropCa: e.target.checked })} />Remove the stored certificate</label>}
            {!form.dropCa && (
              <Field label={connection?.has_ca ? 'Replace the stored certificate' : 'Certificate of the authority'} hint="Paste the text that starts with BEGIN CERTIFICATE." error={errors.ca_pem}>
                {(props) => <textarea {...props} rows={5} maxLength={100_000} spellCheck={false} value={form.ca} onChange={(e) => set({ ca: e.target.value })} />}
              </Field>
            )}
          </details>
        )}
        {grant && (
          <details>
            <summary>Which rights does the account need?</summary>
            <p className="hint">Use an account that can only read, and only what you want to share. For example:</p>
            <CopyBlock label="Rights for a read-only account" text={grant} />
          </details>
        )}
        {server.host && portOk && !local && !known && (
          <label className="check-row">
            <input type="checkbox" checked={form.approved} onChange={(e) => set({ approved: e.target.checked })} />
            <span className="wrap">Allow DataFlowAI to connect to <strong>{server.host}</strong>, port {port}</span>
          </label>
        )}
        {server.host === 'host.docker.internal' && <Note>This is the computer that DataFlowAI runs on. The database there must accept connections from outside its own process.</Note>}
        {save.isError && Object.keys(errors).length === 0 && <ErrorNote error={save.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!complete || save.isPending}>{connection ? 'Save and test' : 'Add and test'}</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
