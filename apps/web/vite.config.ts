import { existsSync, readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

const api = { '/api': { target: process.env.LUNA_API ?? 'http://localhost:7380' } }

/** `vite preview` answers with the headers nginx sends, so the built app is tried under the real policy. */
function servedHeaders(): Record<string, string> {
  const conf = new URL('../../infra/docker/nginx.conf', import.meta.url)
  if (!existsSync(conf)) return {}
  const text = readFileSync(conf, 'utf8')
  const policy = /map \$uri \$content_policy \{[^}]*default "([^"]+)";/.exec(text)?.[1]
  if (!policy) throw new Error('nginx.conf no longer has a default content policy')
  const headers = Array.from(text.matchAll(/add_header (\S+) "([^"]+)" always;/g), ([, name, value]) => [name, value])
  return { ...Object.fromEntries(headers), 'Content-Security-Policy': policy }
}

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: api },
  preview: { port: 4173, proxy: api, headers: servedHeaders() },
  build: {
    assetsInlineLimit: 0, // the content policy refuses data: fonts
    license: { fileName: 'licenses.md' },
    chunkSizeWarningLimit: 900, // the chart engine, loaded only when a chart is shown
  },
  test: { include: ['src/**/*.test.ts'] },
})
