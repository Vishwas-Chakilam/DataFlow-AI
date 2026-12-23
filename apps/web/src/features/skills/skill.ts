export interface SkillText { name: string; description: string; instructions: string }

/** The parts of a SKILL.md that the form shows. Only used for the example, which the server writes. */
export function splitSkill(text: string): SkillText {
  const [, head = '', body = text] = /^---\n([\s\S]*?)\n---\n([\s\S]*)$/.exec(text) ?? []
  const field = (name: string) => new RegExp(`^${name}: (.*)$`, 'm').exec(head)?.[1]?.trim() ?? ''
  return { name: field('name'), description: field('description'), instructions: body.trim() }
}

/** The name rules of the Agent Skills format, as people type. The server checks them again. */
export const skillName = (typed: string) => typed.toLowerCase().replace(/[\s_]+/g, '-').replace(/[^a-z0-9-]/g, '').replace(/-{2,}/g, '-').replace(/^-/, '').slice(0, 64)

export type SkillFile = { skill_md: string } | { zip_base64: string }

export async function readSkillFile(file: File): Promise<SkillFile> {
  if (!/\.zip$/i.test(file.name)) return { skill_md: await file.text() }
  const bytes = new Uint8Array(await file.arrayBuffer())
  let binary = ''
  for (let at = 0; at < bytes.length; at += 8192) binary += String.fromCharCode(...bytes.subarray(at, at + 8192))
  return { zip_base64: btoa(binary) }
}
