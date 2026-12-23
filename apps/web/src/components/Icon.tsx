import type { ReactNode } from 'react'

const disc = <circle cx="12" cy="12" r="9.2" fill="currentColor" stroke="none" />
const inner = { stroke: 'var(--surface)', strokeWidth: 2 }

const ICONS = {
  // stages
  inspect: <><path d="M13 3.5H7a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h4M13 3.5 18.5 9M13 3.5V9h5.5v2" /><circle cx="16" cy="16.5" r="3" /><path d="m18.3 18.8 2.2 2.2" /></>,
  profile: <><rect x="4" y="4" width="16" height="16" rx="2.5" /><path d="M9.3 4v16M14.7 4v16M4 9h16" /></>,
  standardize: <><path d="M4 7h9M17 7h3M4 12h3M11 12h9M4 17h7M15 17h5" /><circle cx="15" cy="7" r="2" /><circle cx="9" cy="12" r="2" /><circle cx="13" cy="17" r="2" /></>,
  deduplicate: <><rect x="4" y="4" width="11" height="11" rx="2.5" /><path d="M18.5 9A1.5 1.5 0 0 1 20 10.5V18a2 2 0 0 1-2 2h-7.5A1.5 1.5 0 0 1 9 18.5" /></>,
  missing: <><path d="M4 6.5A2.5 2.5 0 0 1 6.5 4H11v7H4zM13 4h4.5A2.5 2.5 0 0 1 20 6.5V11h-7zM4 13h7v7H6.5A2.5 2.5 0 0 1 4 17.5z" /><path d="M14.5 14.5h1M18.5 14.5h1M14.5 19h1M18.5 19h1" /></>,
  explore: <><path d="M4 4v14a2 2 0 0 0 2 2h14" /><path d="m8 15 3.5-4.5 3 2.5L20 6" /></>,
  segment: <><circle cx="7.5" cy="8" r="3.5" /><circle cx="17" cy="7" r="2.5" /><circle cx="14" cy="16.5" r="4" /></>,
  train: <><path d="M12 4v16M8 20h8M5 7l14-1.5" /><path d="m5 7-2.5 6h5zM19 5.5 16.5 11.5h5z" /></>,
  export: <><path d="m12 3.5 7.5 4.2v8.6L12 20.5l-7.5-4.2V7.7z" /><path d="M4.7 7.8 12 12l7.3-4.2M12 12v8.3" /></>,
  publish: <><path d="M7 3.5h7L18.5 8v10.5a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2z" /><path d="m9 13.5 2 2 4-4" /></>,
  // states
  done: <>{disc}<path d="m8.3 12.3 2.5 2.5 5-5.3" {...inner} /></>,
  failed: <>{disc}<path d="m9 9 6 6M15 9l-6 6" {...inner} /></>,
  queued: <circle cx="12" cy="12" r="8.5" strokeDasharray="2.7 2.7" />,
  ring: <><circle cx="12" cy="12" r="8.5" opacity=".22" /><path className="spin" d="M12 3.5a8.5 8.5 0 0 1 8.5 8.5" /></>,
  skip: <><circle cx="12" cy="12" r="8.5" /><path d="M8 12h8" /></>,
  eye: <><path d="M2.8 12S6 5.8 12 5.8 21.2 12 21.2 12 18 18.2 12 18.2 2.8 12 2.8 12z" /><circle cx="12" cy="12" r="2.8" /></>,
  alert: <><path d="M12 4 21 19.5H3z" /><path d="M12 10v4.2M12 16.8v.1" /></>,
  clock: <><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></>,
  pause: <path d="M9 6v12M15 6v12" />,
  play: <path d="M8 5.5v13l10.5-6.5z" />,
  stop: <rect x="6.5" y="6.5" width="11" height="11" rx="2" />,
  // interface
  plug: <path d="M9 3.5V8M15 3.5V8M6.5 8h11v3.5a5.5 5.5 0 0 1-11 0zM12 17v3.5" />,
  spark: <path d="M12 4c.6 4.6 3.4 7.4 8 8-4.6.6-7.4 3.4-8 8-.6-4.6-3.4-7.4-8-8 4.6-.6 7.4-3.4 8-8z" />,
  pencil: <path d="m14.5 6 3.5 3.5M5 19l.9-3.9L15.6 5.4a1.9 1.9 0 0 1 2.7 0l.3.3a1.9 1.9 0 0 1 0 2.7L8.9 18.1z" />,
  check: <path d="m5 12.5 4.5 4.5L19 7.5" />,
  close: <path d="m6 6 12 12M18 6 6 18" />,
  plus: <path d="M12 5v14M5 12h14" />,
  arrow: <path d="M4.5 12h15M13.5 6l6 6-6 6" />,
  down: <path d="m6 9.5 6 6 6-6" />,
  right: <path d="m9.5 6 6 6-6 6" />,
  upload: <path d="M12 16V4.5M7 9l5-5 5 5M4.5 15.5V18a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-2.5" />,
  download: <path d="M12 4v11.5M7 11l5 5 5-5M4.5 16v2a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-2" />,
  trash: <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 11.2a2 2 0 0 0 2 1.8h5.4a2 2 0 0 0 2-1.8L17.5 7M10.2 11v5M13.8 11v5" />,
  refresh: <path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3L19.5 9M19.5 4.5V9H15" />,
  search: <><circle cx="11" cy="11" r="6" /><path d="m15.5 15.5 4.5 4.5" /></>,
  menu: <path d="M4 7.5h16M4 12h16M4 16.5h16" />,
  data: <><ellipse cx="12" cy="6" rx="7.5" ry="2.7" /><path d="M4.5 6v12c0 1.5 3.4 2.7 7.5 2.7s7.5-1.2 7.5-2.7V6M4.5 12c0 1.5 3.4 2.7 7.5 2.7s7.5-1.2 7.5-2.7" /></>,
  people: <><circle cx="9" cy="8.2" r="3.4" /><path d="M3 19.2a6 6 0 0 1 12 0M15.8 5a3.4 3.4 0 0 1 0 6.4M17.6 14a6 6 0 0 1 3.4 5.2" /></>,
  runs: <path d="M4.5 6.5h.1M9 6.5h10.5M4.5 12h.1M9 12h10.5M4.5 17.5h.1M9 17.5h10.5" />,
  workflow: <><rect x="3.5" y="4" width="7" height="5.5" rx="1.5" /><rect x="13.5" y="14.5" width="7" height="5.5" rx="1.5" /><path d="M7 9.5v4.7a3 3 0 0 0 3 3h3.5" /></>,
  memory: <><path d="M7 4h10a1.5 1.5 0 0 1 1.5 1.5V20L12 16l-6.5 4V5.5A1.5 1.5 0 0 1 7 4z" /><path d="M9.5 8.5h5" /></>,
  skill: <path d="M12 6.7C10.3 5.3 7.7 4.8 4 4.9v13.2c3.7-.1 6.3.4 8 1.8 1.7-1.4 4.3-1.9 8-1.8V4.9c-3.7-.1-6.3.4-8 1.8zM12 6.7v13.2" />,
  plugin: <path d="M10 5.3a2 2 0 1 1 4 0V7h3.5A1.5 1.5 0 0 1 19 8.5V12h-1.3a2 2 0 1 0 0 4H19v2.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 18.5v-10A1.5 1.5 0 0 1 6.5 7H10z" />,
  gauge: <><path d="M4 17a8.5 8.5 0 1 1 16 0" /><path d="m12 15 4-5" /></>,
  audit: <path d="M8 4.5H6.5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-12a2 2 0 0 0-2-2H16M8.5 3.5h7v3h-7zM8.5 11h7M8.5 15h5" />,
  signout: <path d="M10 4.5H6.5a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2H10M15 8l4 4-4 4M19 12H9.5" />,
  lock: <><rect x="5" y="10.5" width="14" height="9.5" rx="2.5" /><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5" /></>,
  copy: <><rect x="8.5" y="8.5" width="11" height="11" rx="2.5" /><path d="M15.5 8.5V7a2.5 2.5 0 0 0-2.5-2.5H7A2.5 2.5 0 0 0 4.5 7v6A2.5 2.5 0 0 0 7 15.5h1.5" /></>,
  undo: <path d="M8.5 5 4.5 9l4 4M4.5 9H14a5 5 0 0 1 0 10h-4" />,
  redo: <path d="m15.5 5 4 4-4 4M19.5 9H10a5 5 0 0 0 0 10h4" />,
  info: <><circle cx="12" cy="12" r="8.5" /><path d="M12 11.2V16M12 8v.1" /></>,
  table: <><rect x="4" y="5" width="16" height="14" rx="2.5" /><path d="M4 10h16M4 14.5h16M10 10v9" /></>,
  chart: <path d="M5 19.5V12M12 19.5v-15M19 19.5V9" />,
  fit: <path d="M4.5 9V6.5a2 2 0 0 1 2-2H9M15 4.5h2.5a2 2 0 0 1 2 2V9M19.5 15v2.5a2 2 0 0 1-2 2H15M9 19.5H6.5a2 2 0 0 1-2-2V15" />,
  dashboard: <><rect x="4" y="4" width="7" height="9" rx="1.8" /><rect x="13.5" y="4" width="6.5" height="5.5" rx="1.8" /><rect x="13.5" y="12.5" width="6.5" height="7.5" rx="1.8" /><rect x="4" y="16" width="7" height="4" rx="1.4" /></>,
  print: <path d="M7.5 9V4h9v5M7.5 16.5H6a2 2 0 0 1-2-2V11a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v3.5a2 2 0 0 1-2 2h-1.5M7.5 13.5h9V20h-9z" />,
  minus: <path d="M5 12h14" />,
  file: <path d="M13.5 3.5H7a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9zM13.5 3.5V9H19" />,
} satisfies Record<string, ReactNode>

export type IconName = keyof typeof ICONS

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {ICONS[name]}
    </svg>
  )
}

export const stageIcon = (kind: string): IconName => (kind in ICONS ? (kind as IconName) : 'workflow')

/** The DataFlowAI mark: separate streams joining into one result. */
export function Mark({ size = 24 }: { size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth={2.4} strokeLinecap="round">
      <path d="M2.5 5.5h3c6 0 5 6.5 11 6.5M2.5 12h14M2.5 18.5h3c6 0 5-6.5 11-6.5" />
      <circle cx="19.2" cy="12" r="2.8" fill="currentColor" stroke="none" />
    </svg>
  )
}
