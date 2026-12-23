import type { ReactNode } from 'react'
import { Mark } from '../../components/Icon'
import { Aurora } from '../../components/ui'

/** The page around everything a person can do before they are signed in. */
export function AuthFrame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="sign-in">
      <title>{`${title} · DataFlowAI`}</title>
      <main>
        <span className="brand"><Mark size={26} />DataFlowAI</span>
        {children}
      </main>
      <Aurora>
        <h2>From a raw file to results you can check</h2>
        <p className="lead">Every row is accounted for, every decision has a reason, and every number links to the stage that made it.</p>
      </Aurora>
    </div>
  )
}
