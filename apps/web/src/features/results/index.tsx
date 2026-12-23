import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { Link, useParams } from 'react-router'
import type { Run } from '../../api/types'
import { Changes } from './Changes'
import { DataQuality } from './DataQuality'
import { Downloads } from './Downloads'
import { Insights } from './Insights'
import type { Tab } from './logic'
import { Model } from './Model'
import { Overview } from './Overview'
import { comparisonQuery } from './queries'
import './results.css'

const TABS: { id: Tab; label: string; view: (props: { run: Run }) => React.ReactNode }[] = [
  { id: 'overview', label: 'Overview', view: Overview },
  { id: 'changes', label: 'Changes', view: Changes },
  { id: 'data', label: 'Data quality', view: DataQuality },
  { id: 'insights', label: 'Findings', view: Insights },
  { id: 'model', label: 'Model', view: Model },
  { id: 'downloads', label: 'Downloads', view: Downloads },
]

/** Results of one run. Each tab has its own address, so it can be shared, reloaded and reached with Back. */
export function ResultsTabs({ run }: { run: Run }) {
  const { tab } = useParams()
  const comparison = useQuery(comparisonQuery(run.id))
  const tabs = TABS.filter((t) => t.id !== 'changes' || Boolean(comparison.data) || tab === 'changes')
  const current = tabs.find((t) => t.id === tab) ?? tabs[0]!
  const strip = useRef<HTMLElement>(null)
  useEffect(() => {
    const active = strip.current?.querySelector<HTMLElement>('[aria-current]')
    if (strip.current && active) strip.current.scrollLeft = active.offsetLeft - 24
  }, [current.id])
  const View = current.view
  return (
    <div className="results">
      <nav className="tabs" aria-label="Results" ref={strip}>
        {tabs.map((t) => (
          <Link key={t.id} to={`/runs/${run.id}/${t.id}`} aria-current={t.id === current.id ? 'page' : undefined} preventScrollReset>{t.label}</Link>
        ))}
      </nav>
      <div className="results-body" key={current.id}><View run={run} /></div>
    </div>
  )
}
