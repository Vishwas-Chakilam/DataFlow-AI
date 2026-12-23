import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { Run } from '../../api/types'
import { Icon } from '../../components/Icon'
import { Load } from '../../components/ui'
import { logLine } from './logic'
import { historyQuery } from './useRunEvents'

const clock = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
const day = new Intl.DateTimeFormat('en-GB', { weekday: 'long', day: 'numeric', month: 'long' })

/** Everything that happened, newest first, as the server recorded it. */
export function Activity({ run, titleOf }: { run: Run; titleOf: (id: string) => string }) {
  const history = useQuery(historyQuery(run.id, useQueryClient()))
  return (
    <Load query={history} rows={8}>
      {(events) => {
        const lines = events.map((e) => logLine(e, titleOf)).filter((l) => l !== null).toReversed()
        if (!lines.length) return <p className="muted">Nothing has happened yet. The run is waiting for a worker.</p>
        return (
          <ol className="run-log">
            {lines.map((l, i) => {
              const date = day.format(new Date(l.at))
              const first = i === 0 || day.format(new Date(lines[i - 1]!.at)) !== date
              return (
                <li key={l.seq}>
                  {first && <h3>{date}</h3>}
                  <div><time dateTime={l.at}>{clock.format(new Date(l.at))}</time><span className={`tone-${l.label.tone}`}><Icon name={l.label.icon} size={16} /></span><span>{l.text}</span></div>
                </li>
              )
            })}
          </ol>
        )
      }}
    </Load>
  )
}
