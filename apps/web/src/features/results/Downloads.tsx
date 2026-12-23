import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { queries } from '../../api/queries'
import type { Artifact, Run } from '../../api/types'
import { bytes, humanize } from '../../components/format'
import { Icon } from '../../components/Icon'
import { CopyBlock, Digest, Empty, ErrorNote, Load, Note, Segmented } from '../../components/ui'
import { useDownload } from '../models/ModelCard'
import { SaveToLibrary } from '../settings/SaveToLibrary'
import { FILE, howToUse, sortFiles, whyMissing, type Shell } from './logic'
import { WhyNoModel } from './Model'
import { More, Section } from './parts'

export function Downloads({ run }: { run: Run }) {
  const artifacts = useQuery(queries.artifacts(run.id))
  const model = useQuery({ ...queries.model(run.id), enabled: run.has_prediction_contract })
  return (
    <Load query={artifacts}>
      {(files) => {
        const { offered, internal } = sortFiles(files)
        const known = model.data?.models ?? []
        const rank = (f: Artifact) => { const at = known.findIndex((m) => m.file_name === f.name); return at < 0 ? known.length : at }
        const bundles = offered.filter((f) => f.kind === 'bundle').toSorted((a, b) => rank(a) - rank(b))
        const others = offered.filter((f) => f.kind !== 'bundle')
        // Downloads from before pickle files were offered hold model.onnx and their own instructions.
        const pickled = bundles.some((b) => known.some((m) => m.file_name === b.name))
        const stage = new Map(run.nodes.map((n) => [n.node_id, n.kind]))
        if (offered.length === 0) {
          const why = whyMissing(run, ['publish'])
          return <Empty icon={why.icon} title="No files yet">{why.text}</Empty>
        }
        return (
          <>
            {bundles.length === 0 && <WhyNoModel run={run} />}
            {bundles.length > 0 && (
              <Section title={bundles.length === 1 ? 'Your model' : 'Your models'}>
                {pickled && <Note tone="attention" icon="alert">Each model is a Python pickle file. Opening a pickle file runs code, so open only files that come from people you trust.</Note>}
                <ul className="rows files">
                  {bundles.map((f) => {
                    const about = known.find((m) => m.file_name === f.name)
                    return <File key={f.id} file={f} source={run.dataset_name} title={about?.name} note={about?.recommended ? 'Luna recommends this one.' : undefined} text={about || model.isPending ? undefined : 'README.md in the download explains how to use it.'} main={about?.recommended ?? bundles.length === 1} />
                  })}
                </ul>
              </Section>
            )}
            {pickled && bundles.some((b) => b.downloadable) && <UseIt forecast={model.data?.task === 'forecast'} />}
            {others.length > 0 && <Section title="Data and reports"><ul className="rows files">{others.map((f) => <File key={f.id} file={f} source={run.dataset_name} />)}</ul></Section>}
            {internal.length > 0 && (
              <More title={`Working files that stay inside DataFlowAI (${internal.length})`}>
                <p className="hint">Listed so that every output is accounted for. They hold row-level data or parts of the models, and are deleted with the dataset.</p>
                <ul className="rows">
                  {internal.map((f) => (
                    <li key={f.id}><div className="grow"><p className="wrap">{f.name}</p><p className="sub">From the “{humanize(stage.get(f.node_id) ?? f.node_id)}” stage, {bytes(f.bytes)}</p></div><Digest value={f.sha256} /></li>
                  ))}
                </ul>
              </More>
            )}
          </>
        )
      }}
    </Load>
  )
}

function File({ file, source, title, note, text, main }: { file: Artifact; source: string; title?: string; note?: string; text?: string; main?: boolean }) {
  const words = FILE[file.kind]!
  const name = title ?? words.title
  const download = useDownload(file)
  return (
    <li>
      <span className="tile"><Icon name={file.kind === 'bundle' ? 'export' : 'file'} /></span>
      <div className="grow">
        <p className="title">{name}</p>
        <p className="sub">{note} {text ?? words.text}</p>
        {file.contains_records && <p className="sub">Contains past records in scaled form, or totals of very few records. Protect it like the original data.</p>}
        <p className="sub">{file.name}, {bytes(file.bytes)} · SHA-256 <Digest value={file.sha256} /></p>
        {download.isError && <ErrorNote error={download.error} />}
      </div>
      {file.downloadable
        ? (
          <div className="file-actions">
            <SaveToLibrary artifact={file} source={source} />
            <button type="button" className={main ? 'btn primary' : 'btn'} disabled={download.isPending} onClick={() => download.mutate()}><Icon name="download" size={16} />Download<span className="sr-only"> {name}</span></button>
          </div>
        )
        : <span className="withheld"><Icon name="lock" size={15} />{file.withheld_reason ?? 'You cannot download this file.'}</span>}
    </li>
  )
}

function UseIt({ forecast }: { forecast: boolean }) {
  const [shell, setShell] = useState<Shell>(() => (navigator.userAgent.includes('Windows') ? 'windows' : 'unix'))
  const steps = howToUse(shell, forecast)
  return (
    <Section title="How to use a downloaded model" hint={`Unzip the download and open a terminal in its folder. ${forecast ? 'It continues from the history it learned from; give it a file with newer records to continue from those.' : 'Put your new records in input.csv.'} Only the install step needs a network.`}>
      <div className="stack">
        <Segmented name="shell" legend="Where you want to use it" hideLegend value={shell} onChange={setShell}
          options={[{ value: 'windows', label: 'Windows' }, { value: 'unix', label: 'Linux or macOS' }, { value: 'notebook', label: 'Notebook' }]} />
        <CopyBlock text={steps} label={shell === 'notebook' ? 'Notebook lines' : 'Commands to use the model'} />
        <p className="hint">{shell === 'notebook' ? 'Install the packages from requirements.txt first. README.md also shows how to put the model behind an API.' : <>Needs Python 3.12. The <code>--check</code> step confirms that this computer gives the tested answers before you rely on them.</>}</p>
        <p className="hint">README.md in the download has every step. REASONS.md says how good the model is, why it was chosen and when not to use it.</p>
      </div>
    </Section>
  )
}
