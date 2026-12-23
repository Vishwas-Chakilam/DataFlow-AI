import type { AuditEntry, Role } from '../../api/types'
import { bytes, duration, humanize } from '../../components/format'
import { errorWord, ROLE } from '../../components/words'
import { changedRules } from '../settings/rules'

const ACTION: Record<string, string> = {
  'member.invite': 'Invited someone', 'member.invite_withdrawn': 'Withdrew an invitation', 'member.join': 'Joined the organization', 'member.change': 'Changed someone’s access',
  'password.change': 'Changed their password', 'password.reset_link': 'Made a new password link', 'password.reset': 'Set a new password from a link',
  'organization.rename': 'Renamed the organization', 'organization.policy': 'Changed the organization’s rules',
  'sign_in.paused': 'Sign-in paused after wrong passwords', 'sign_in.denied': 'Sign-in refused', 'session.start': 'Signed in', 'session.end': 'Signed out', 'project.create': 'Created a project',
  'upload.reserve': 'Started an upload', 'upload.complete': 'Finished an upload',
  'dataset.combine': 'Combined files', 'dataset.ready': 'Dataset accepted', 'dataset.rejected': 'Dataset not accepted', 'dataset.delete_requested': 'Asked to delete a dataset', 'dataset.deleted': 'Dataset deleted',
  'run.create': 'Started a run', 'run.pending': 'Run is starting', 'run.running': 'Run is working', 'run.pausing': 'Run is pausing', 'run.paused': 'Run paused', 'run.waiting_review': 'Run is waiting for review',
  'run.cancelling': 'Run is stopping', 'run.cancelled': 'Run stopped', 'run.completed': 'Run finished', 'run.completed_partial': 'Run finished with gaps', 'run.failed': 'Run failed',
  'run.command.pause': 'Asked to pause a run', 'run.command.resume': 'Asked to resume a run', 'run.command.cancel': 'Asked to stop a run',
  'run.command.approve': 'Approved a review', 'run.command.reject': 'Rejected a review',
  'review.approved': 'Review approved', 'review.rejected': 'Review rejected', 'review.expired': 'Review expired', 'review.cancelled': 'Review closed because the run stopped',
  'node.committed': 'Stage finished', 'node.recovered': 'Stage recovered after an interruption', 'plan.luna': 'Luna made a plan', 'plan.replan': 'Luna checked the plan',
  'library.save': 'Saved a file to the library', 'library.edit': 'Changed a library entry', 'library.remove': 'Removed a library entry',
  'connection.create': 'Added a connection', 'connection.edit': 'Changed a connection', 'connection.delete': 'Deleted a connection', 'connection.check': 'Asked to test a connection',
  'connection.checked': 'Connection tested', 'connection.key_rotated': 'Password sealed with a new key', 'connection_host.approve': 'Approved a server', 'connection_host.remove': 'Withdrew approval of a server',
  'import_source.create': 'Set up an import', 'import_source.delete': 'Deleted an import', 'import.start': 'Started an import', 'import.finished': 'Import finished', 'import.failed': 'Import failed',
  'trigger.create': 'Set up an automatic run', 'trigger.edit': 'Changed an automatic run', 'trigger.delete': 'Deleted an automatic run', 'trigger.pause': 'Automatic run paused', 'trigger.resume': 'Automatic run resumed',
  'trigger.run_now': 'Asked for an automatic run now', 'trigger.run': 'Automatic run started', 'trigger.failed': 'Automatic run failed', 'trigger.token_replace': 'Made a new token', 'trigger.token_revoke': 'Withdrew a token',
  'access.withdrawn_again': 'Removed again after a restore',
  'alert_rule.set': 'Changed an alert rule', 'alert.acknowledge': 'Took on an alert',
  'memory.saved': 'Luna saved what it learned', 'memory.noted': 'Added a note', 'memory.corrected': 'Corrected a memory', 'memory.deleted': 'Deleted a memory', 'memory.cleared': 'Deleted a project’s memories',
  'memory.switched_on': 'Turned memory on', 'memory.switched_off': 'Turned memory off', 'memory.store_added': 'Agreed to use an outside memory store', 'memory.store_in_use': 'Outside memory store in use',
  'memory.store_key_changed': 'Changed the key of a memory store', 'memory.store_stopped': 'Stopped using a memory store', 'memory.store_emptied': 'Memory store emptied', 'memory.store_abandoned': 'Gave up emptying a memory store',
  'skill.added': 'Added a skill', 'skill.changed': 'Changed a skill', 'skill.enabled': 'Turned a skill on', 'skill.disabled': 'Turned a skill off', 'skill.deleted': 'Deleted a skill',
  'plugin.installed': 'Installed a plugin', 'plugin.updated': 'Updated a plugin', 'plugin.enabled': 'Turned a plugin on', 'plugin.disabled': 'Turned a plugin off', 'plugin.removed': 'Removed a plugin',
  'template.create': 'Created a workflow', 'template.publish': 'Published a workflow', 'artifact.download_issued': 'Asked to download a file', 'artifact.downloaded': 'File downloaded',
}
export const actionWord = (action: string) => ACTION[action] ?? humanize(action)

const OBJECT: Record<string, string> = { run: 'Run', template: 'Workflow', dataset_version: 'Dataset version', upload: 'Upload', project: 'Project', artifact: 'File', user: 'Person', library_item: 'Library entry', invitation: 'Invitation', tenant: 'Organization',
  connection: 'Connection', connection_host: 'Server', import_source: 'Import', import: 'Import', trigger: 'Automatic run', memory: 'Memory', memory_store: 'Memory store', skill: 'Skill', plugin: 'Plugin', alert: 'Alert', alert_rule: 'Alert rule' }
export const objectWord = (type: string) => OBJECT[type] ?? humanize(type)

const PAGE: Record<string, string> = { run: '/runs/', template: '/workflows/', project: '/projects/', skill: '/skills/' }
export const objectLink = (entry: AuditEntry) => (PAGE[entry.object_type] ? `${PAGE[entry.object_type]}${entry.object_id}` : null)

/** The part of the recorded detail a person can use. IDs and digests stay in the object column. */
export function auditDetail(entry: AuditEntry, stageWord: (nodeId: string) => string): string {
  const { detail } = entry
  const parts: string[] = []
  if (entry.action === 'organization.policy') return changedRules(detail).join('. ')
  if (typeof detail.role === 'string') parts.push(ROLE[detail.role as Role] ?? humanize(detail.role))
  if (typeof detail.can_access_raw === 'boolean') parts.push(`Raw data ${detail.can_access_raw ? 'on' : 'off'}`)
  if (typeof detail.can_download_models === 'boolean') parts.push(`Model downloads ${detail.can_download_models ? 'on' : 'off'}`)
  if (typeof detail.disabled === 'boolean') parts.push(detail.disabled ? 'Account turned off' : 'Account turned on')
  if (typeof detail.seconds === 'number') parts.push(`For ${duration(detail.seconds)}`)
  if (typeof detail.node_id === 'string') parts.push(stageWord(detail.node_id))
  if (typeof detail.name === 'string') parts.push(detail.name)
  if (typeof detail.kind === 'string') parts.push(humanize(detail.kind))
  if (typeof detail.host === 'string') parts.push(`${detail.host}, port ${String(detail.port)}`)
  if (typeof detail.bytes === 'number') parts.push(bytes(detail.bytes))
  if (typeof detail.error_code === 'string') parts.push(errorWord(detail.error_code))
  if (detail.scan === 'clean') parts.push('Malware scan: clean')
  if (detail.scan === 'not_scanned') parts.push('Not scanned for malware')
  if (detail.scan === 'infected') parts.push('Malware found')
  if (typeof detail.fallback === 'string') parts.push('Built-in rules were used')
  if (typeof detail.digest === 'string' && detail.digest === detail.previous) parts.push('No change')
  return parts.join('. ')
}
