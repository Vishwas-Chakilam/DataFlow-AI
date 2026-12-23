import type { DatasetVersion, NodeState, Role, RunStatus } from '../api/types'
import type { IconName } from './Icon'

/** Every state the interface shows has a tone, an icon and a word. Colour never carries meaning alone. */
export type Tone = 'neutral' | 'active' | 'good' | 'attention' | 'problem'
export interface Label { word: string; tone: Tone; icon: IconName }

export const RUN_STATUS: Record<RunStatus, Label> = {
  pending: { word: 'Starting', tone: 'neutral', icon: 'clock' },
  running: { word: 'Running', tone: 'active', icon: 'ring' },
  pausing: { word: 'Pausing after current stages', tone: 'active', icon: 'ring' },
  paused: { word: 'Paused', tone: 'neutral', icon: 'pause' },
  waiting_review: { word: 'Waiting for review', tone: 'attention', icon: 'eye' },
  cancelling: { word: 'Stopping', tone: 'active', icon: 'ring' },
  completed: { word: 'Finished', tone: 'good', icon: 'done' },
  completed_partial: { word: 'Finished with gaps', tone: 'attention', icon: 'alert' },
  failed: { word: 'Failed', tone: 'problem', icon: 'failed' },
  cancelled: { word: 'Stopped', tone: 'neutral', icon: 'stop' },
}

export const NODE_STATE: Record<NodeState, Label> = {
  queued: { word: 'Queued', tone: 'neutral', icon: 'queued' },
  active: { word: 'Working', tone: 'active', icon: 'ring' },
  waiting: { word: 'Needs review', tone: 'attention', icon: 'eye' },
  skipped: { word: 'Skipped', tone: 'neutral', icon: 'skip' },
  failed: { word: 'Failed', tone: 'problem', icon: 'failed' },
  cancelled: { word: 'Stopped', tone: 'neutral', icon: 'stop' },
  completed: { word: 'Done', tone: 'good', icon: 'done' },
}

export const ENDED_RUN: ReadonlySet<RunStatus> = new Set(['completed', 'completed_partial', 'failed', 'cancelled'])

export const DATASET_STATUS: Record<'inspecting' | 'ready' | 'rejected' | 'deleted', Label> = {
  inspecting: { word: 'Checking', tone: 'active', icon: 'ring' },
  ready: { word: 'Ready', tone: 'good', icon: 'done' },
  rejected: { word: 'Not accepted', tone: 'problem', icon: 'failed' },
  deleted: { word: 'Deleted', tone: 'neutral', icon: 'trash' },
}

export const SCAN: Record<'clean' | 'infected' | 'not_scanned', Label> = {
  clean: { word: 'Malware scan: clean', tone: 'good', icon: 'check' },
  infected: { word: 'Malware found', tone: 'problem', icon: 'alert' },
  not_scanned: { word: 'Not scanned for malware', tone: 'attention', icon: 'alert' },
}

export const ATTEMPT: Record<string, Label> = {
  started: { word: 'Running', tone: 'active', icon: 'ring' },
  committed: { word: 'Finished', tone: 'good', icon: 'done' },
  recovered: { word: 'Recovered after an interruption', tone: 'good', icon: 'refresh' },
  failed: { word: 'Failed', tone: 'problem', icon: 'failed' },
  cancelled: { word: 'Stopped', tone: 'neutral', icon: 'stop' },
  lost: { word: 'Interrupted; the worker stopped responding', tone: 'attention', icon: 'alert' },
}

export const ROLE: Record<Role, string> = { viewer: 'Viewer', analyst: 'Analyst', reviewer: 'Reviewer', developer: 'Developer', admin: 'Admin' }

export const ROLE_MEANING: Record<Role, string> = {
  viewer: 'Reads results and reports.',
  analyst: 'Uploads files, starts runs and edits workflows.',
  reviewer: 'Does what an analyst does, decides reviews and reads the audit log.',
  developer: 'Does what an analyst does, uses the connections, skills and plugins that admins add, lets other systems start runs, and watches the system.',
  admin: 'Does all of this, adds connections, skills, plugins, memory stores and the model, and manages people and the organization’s rules.',
}

/** The same groups the server checks. These only decide what is shown; the server decides what is allowed. */
export const canEdit = (role: Role) => role !== 'viewer'
export const canReview = (role: Role) => role === 'reviewer' || role === 'admin'
export const canBuild = (role: Role) => role === 'developer' || role === 'admin'
export const canOperate = canBuild
export const canAudit = (role: Role) => canReview(role) || canBuild(role)
export const canAdminister = (role: Role) => role === 'admin'
/** Sets up what everyone else uses: connections, skills, plugins, memory and the model. */
export const canConfigure = canAdminister

export const LOGICAL_TYPE: Record<string, string> = {
  number: 'Number', integer: 'Whole number', date: 'Date', datetime: 'Date and time', boolean: 'Yes / no',
  category: 'Category', identifier: 'ID', text: 'Free text', empty: 'Empty',
}

const PROGRESS: Record<string, string> = {
  checking_structure: 'Checking the structure', reading_rows: 'Reading rows', writing_table: 'Saving the table', reading_types: 'Reading types',
  profiling_columns: 'Measuring columns', counting_repeats: 'Counting repeats', converting_values: 'Converting values',
  comparing_records: 'Comparing records', measuring_gaps: 'Measuring gaps', loading_columns: 'Loading columns',
  measuring_patterns: 'Measuring patterns', comparing_groups: 'Comparing groups', ranking_charts: 'Ranking charts',
  choosing_columns: 'Choosing columns', comparing_group_counts: 'Comparing group counts', testing_stability: 'Testing stability',
  reading_table: 'Reading the table', fixing_holdout: 'Setting rows aside for the final test', checking_fields: 'Checking fields',
  training_baseline: 'Scoring simple guesses to beat',
  converting: 'Converting the model', scoring_holdout: 'Testing on the rows set aside', reading_model: 'Reading the model',
  building_bundle: 'Building the download', checking_parity: 'Checking predictions match', done: 'Finishing',
}
const MODEL_STEP: Record<string, string> = { training: 'Teaching and testing', finishing: 'Building', checking: 'Checking the download of' }
const MODEL_NAME: Record<string, string> = {
  linear: 'the weighted score', neighbors: 'similar past cases', forest: 'the decision trees', extra_trees: 'the random trees', boosting: 'the trees that learn from mistakes', neural: 'the neural network',
  smoothing: 'trend and season', kmeans: 'groups around a centre', mixture: 'overlapping groups', hierarchy: 'step-by-step groups', isolation: 'the odd-record finder',
}
export function progressWord(code: string | null): string {
  if (code && PROGRESS[code]) return PROGRESS[code]
  const [, step, model] = /^([a-z]+)_(.+)$/.exec(code ?? '') ?? []
  return step && model && MODEL_STEP[step] && MODEL_NAME[model] ? `${MODEL_STEP[step]} ${MODEL_NAME[model]}` : 'Working'
}

const FALLBACK: Record<string, string> = {
  provider_denied_by_policy: 'Your organization’s policy does not allow an outside planning model.',
  provider_unavailable: 'The planning model could not be reached.',
  provider_timeout: 'The planning model took too long to answer.',
  invalid_proposal: 'The planning model proposed a plan that failed the checks.',
  no_progress: 'The planning model repeated itself without improving its plan.',
  step_limit: 'The planning model used up its allowed steps.',
  unsafe_request: 'A request to the planning model was stopped by the privacy guard.',
}
export const fallbackWord = (code: string) => FALLBACK[code] ?? 'The planning model could not be used.'

export const plannerWord = (planner: string | null) =>
  planner === null ? 'Not planned by Luna' : planner.startsWith('luna-rules') ? 'Luna, using its built-in rules' : `Luna, with ${planner}`

const ERROR_CODE: Record<string, string> = {
  connector_off: 'Connections are switched off', address_not_allowed: 'The server is not approved', source_unreachable: 'The server did not answer', source_login_failed: 'The server refused the account',
  source_tls_failed: 'A secure connection could not be made', source_not_found: 'The table or file was not found', source_failed: 'The server stopped the request',
  columns_missing: 'The file lacks columns the setup needs', run_failed: 'The run failed', limit_exceeded: 'It was too large', empty_file: 'There were no rows',
  resource_exhausted: 'It ran out of memory', job_timeout: 'It took too long', job_crashed: 'It stopped unexpectedly',
  storage_unavailable: 'Storage could not be reached', checksum_mismatch: 'A stored file did not match its checksum',
  parity_failed: 'The exported model gave different predictions', policy_denied: 'Policy does not allow it', cancelled: 'It was stopped',
  scanner_unavailable: 'The malware scanner could not be reached', worker_lost: 'The worker doing it stopped responding',
  internal: 'An unexpected problem in DataFlowAI', unsupported_format: 'The file format is not supported',
  encoding_unreadable: 'The text in the file could not be read', structure_invalid: 'The file’s rows and columns did not line up',
  too_many_rejected_rows: 'Too many rows could not be read', quota_exceeded: 'The storage allowance was used up',
  column_not_found: 'A column it needed was missing', row_conservation_failed: 'The row counts did not add up, so the result was refused',
  insufficient_evidence: 'There was too little data to work with', export_unavailable: 'The model could not be exported', malware_detected: 'Malware was found in the file',
}
export const errorWord = (code: string) => ERROR_CODE[code] ?? 'It hit a problem'

export const FILE_FORMAT: Record<DatasetVersion['file_format'], string> = {
  csv: 'CSV', jsonl: 'JSON Lines', json: 'JSON', xlsx: 'Excel', xls: 'Excel 97–2003', parquet: 'Parquet', arrow: 'Arrow', orc: 'ORC', avro: 'Avro', zip: 'Zip',
}
