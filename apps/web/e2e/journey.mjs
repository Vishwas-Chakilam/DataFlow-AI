/**
 * The analyst's whole journey in a real browser, against the running stack.
 *
 *   node e2e/journey.mjs [--shots DIR] [--url http://127.0.0.1:7390] [--project dataflow-test] [--data DIR] [--channel msedge]
 *
 * An admin sets up a new organization from a one-time link and invites people, who choose their own
 * passwords. An analyst uploads synthetic invoices, states a prediction, reloads mid-run, opens every
 * result, checks the numbers against the known counts and downloads the model. Then, side by side:
 * repeats the run on the next period's file, describes a file nobody has explained, builds a workflow,
 * lets someone who is no data scientist train and compare two models, keeps a finding on a dashboard
 * and opens its report, combines two files, looks at the timeline, the memory and the System page,
 * signs in as the other roles and as another organization, and opens each page at three widths. Fails
 * on sideways scrolling, console errors or a missing page heading.
 *
 * The link to Temporal is offered only to the first organization ever made on a stack. On a stack that
 * was used before, the walk checks the explanation instead and prints that the link was not tried.
 *
 * It creates organizations, so it runs against the test stack and never against the one people use.
 */
import { AsyncLocalStorage } from 'node:async_hooks'
import { Buffer } from 'node:buffer'
import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { mkdirSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { URL } from 'node:url'
import { parseArgs } from 'node:util'
import { chromium } from 'playwright'

const { values: args } = parseArgs({ options: {
  shots: { type: 'string' }, url: { type: 'string', default: 'http://127.0.0.1:7390' }, project: { type: 'string', default: 'dataflow-test' }, channel: { type: 'string', default: 'chrome' }, // an installed browser: chrome or msedge
  data: { type: 'string', default: resolve(import.meta.dirname, '../../../tests/fixtures/generated') },
} })
const contract = JSON.parse(readFileSync(join(args.data, 'invoices.contract.json'), 'utf8'))
const expected = JSON.parse(readFileSync(join(args.data, 'invoices.expected.json'), 'utf8'))
if (args.shots) mkdirSync(args.shots, { recursive: true })

const problems = []
const check = (ok, what) => { console.log(`${ok ? 'pass' : 'FAIL'}  ${what}`); if (!ok) problems.push(what) }
const browser = await chromium.launch({ channel: args.channel })
const opened = new AsyncLocalStorage() // the contexts and pages of the step that is running
async function newContext() {
  const made = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true })
  opened.getStore()?.contexts.push(made)
  return made
}
const context = await newContext() // the analyst's browser, shared by the steps that work on the first project
async function newPage(from = context) {
  const page = await from.newPage()
  opened.getStore()?.pages.push(page)
  page.on('pageerror', (e) => check(false, `script error on ${page.url()}: ${e.message}`))
  page.on('console', (m) => { if (m.type() === 'error' && !/status of (401|404)|ERR_INTERNET_DISCONNECTED/.test(m.text())) check(false, `console error on ${page.url()}: ${m.text().slice(0, 200)}`) })
  return page
}
const shot = async (page, name) => { if (args.shots) await page.screenshot({ path: join(args.shots, `${name}.png`), fullPage: true }) }
/** How many there are, once the first has appeared. What must not be there is counted without waiting. */
const count = async (what, expected = true) => { if (expected) await what.first().waitFor({ timeout: 10000 }).catch(() => {}); return what.count() }
const settled = async (page) => { await page.waitForLoadState('networkidle', { timeout: 4000 }).catch(() => {}); await page.waitForTimeout(350) }
const textOf = async (page) => (await page.locator('main').innerText()).replace(/\s+/g, ' ')
const file = (name) => join(args.data, name)
const finished = (page) => page.getByRole('link', { name: 'See the results' }).waitFor({ timeout: 240000 })
const runId = async (page) => { await page.waitForURL(/\/runs\/[0-9a-f-]{36}/, { timeout: 20000 }); return page.url().match(/runs\/([0-9a-f-]{36})/)[1] }

const signedIn = (page) => page.getByRole('navigation', { name: 'Main' }).first().waitFor({ state: 'attached' })
const newPassword = () => randomBytes(18).toString('base64url')
const tag = randomBytes(3).toString('hex')

/** The link that `scripts/luna.py organization` prints: only whoever runs the server can make one. */
function organizationLink() {
  const made = execFileSync('docker', ['exec', `${args.project}-api-1`, 'python', '-m', 'luna_platform.accounts', 'new-organization'], { encoding: 'utf8' })
  return `${args.url}/join#${made.trim()}`
}

async function setUp(page, organization) {
  const person = { email: `admin-${tag}@${organization.toLowerCase().replaceAll(' ', '-')}.example`, password: newPassword() }
  await page.goto(organizationLink())
  await page.getByRole('heading', { name: 'Set up your organization' }).waitFor()
  check(!page.url().includes('#'), 'a one-time link does not stay in the address')
  await page.getByLabel('Name of your organization').fill(organization)
  await page.getByLabel('Your name').fill('First Admin')
  await page.getByLabel('Email').fill(person.email)
  await page.getByLabel('Password', { exact: true }).fill(person.password)
  await page.getByRole('button', { name: 'Create organization' }).click()
  await signedIn(page)
  return person
}

/** The admin makes a link in one browser; the person opens it in another and picks a password. */
async function invite(admin, role) {
  const person = { email: `${role.toLowerCase()}-${tag}@first.example`, password: newPassword() }
  await admin.goto(`${args.url}/people`)
  await admin.getByRole('button', { name: 'Invite someone' }).click()
  const dialog = admin.getByRole('dialog')
  await dialog.getByLabel('Email').fill(person.email)
  await dialog.getByRole('radio', { name: role, exact: true }).check()
  await dialog.getByRole('button', { name: 'Create invitation link' }).click()
  const link = (await admin.getByLabel('Invitation link').innerText()).trim()
  await admin.getByRole('button', { name: 'Done' }).click()
  const own = await newContext()
  const page = await newPage(own)
  await page.goto(link)
  await page.getByLabel('Your name').fill(`Test ${role}`)
  await page.getByLabel('Password', { exact: true }).fill(person.password)
  await page.getByRole('button', { name: 'Join', exact: true }).click()
  await signedIn(page)
  await own.close()
  return person
}

async function createProject(page, name) {
  await settled(page)
  const first = page.getByRole('button', { name: 'Create a project' })
  await (await first.isVisible() ? first : page.getByRole('button', { name: 'New project' }).first()).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox').first().fill(name)
  await dialog.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/projects\/[0-9a-f-]{36}$/)
  await page.getByText('Drop a file here').waitFor()
}

/** A browser and a project of its own, so a step does not depend on what the others do. */
async function workspace(name) {
  const page = await newPage(await newContext())
  await signIn(page, people.Analyst)
  await createProject(page, name)
  return page
}

const fileRow = (page, name) => page.getByRole('listitem').filter({ hasText: name }).filter({ has: page.getByRole('button', { name: 'Describe this data' }) })

/** Uploads a table written here and waits until it is checked and ready. */
async function uploadTable(page, name, rows) {
  await page.locator('input[type=file]').setInputFiles({ name, mimeType: 'text/csv', buffer: Buffer.from(rows.map((row) => row.join(',')).join('\n') + '\n') })
  await fileRow(page, name).waitFor({ timeout: 90000 })
}

async function signIn(page, { email, password }) {
  await page.goto(args.url)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password', { exact: true }).fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await signedIn(page)
}

const people = {}
async function accounts() {
  const own = await newContext()
  const admin = await newPage(own)
  people.Admin = await setUp(admin, `First ${tag}`)
  await settled(admin)
  await shot(admin, '00-new-organization')
  for (const role of ['Analyst', 'Viewer', 'Developer']) people[role] = await invite(admin, role)
  await admin.goto(`${args.url}/people`)
  await admin.getByText(people.Developer.email).waitFor()
  check(await count(admin.getByRole('list', { name: 'People' }).getByRole('listitem')) === 4, 'the admin sees everyone who joined')
  await settled(admin)
  await shot(admin, '00-people')
  await own.close()
  return true
}

async function journey(page) {
  await page.goto(args.url)
  await page.getByRole('heading', { name: 'Sign in' }).waitFor()
  await shot(page, '01-sign-in')
  await page.getByLabel('Email').fill(people.Analyst.email)
  await page.getByLabel('Password', { exact: true }).fill('not the right password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  check(/email and password do not match/i.test(await page.getByRole('alert').innerText()), 'a wrong password is refused')
  await signIn(page, people.Analyst)

  // Home opens the current project, or offers to create the first one.
  await createProject(page, `Browser check ${Date.now() % 1e6}`)
  check(true, 'creating a project opens it, ready for a file')
  await shot(page, '02-empty-project')

  await page.locator('input[type=file]').setInputFiles(file('invoices.csv'))
  const analyze = page.getByRole('link', { name: 'Set up a run' })
  await analyze.waitFor({ timeout: 60000 })
  await shot(page, '03-uploaded')
  await analyze.click()
  await page.waitForURL(/new-run/)
  await settled(page)
  await shot(page, '04-new-run')
  await describe(page)
  await shot(page, '05-new-run-filled')
  await page.getByRole('button', { name: 'Start the run' }).click()

  const run = await runId(page)
  await page.getByRole('button', { name: 'Stop' }).waitFor()
  await shot(page, '06-run-live')
  await page.reload() // someone closes the laptop and comes back
  await page.getByRole('navigation', { name: 'This run' }).waitFor()
  check(true, 'reloading mid-run restores the run')
  await context.setOffline(true)
  await page.waitForTimeout(2500)
  await context.setOffline(false)
  await finished(page)
  check(true, 'the page follows the run to its end after losing the connection')
  await settled(page)
  await shot(page, '07-run-finished-plan')

  await page.goto(`${args.url}/runs/${run}/overview`)
  await settled(page)
  await shot(page, '08-overview')
  const overview = await textOf(page)
  check(overview.includes(expected.resolved_rows.toLocaleString('en-US')), 'overview shows the analyzed rows')
  check(overview.includes(expected.source_rows.toLocaleString('en-US')), 'overview shows the source rows')
  check(/(model is|models are) ready to use/.test(overview), 'overview says the model is ready')
  check(/What this data is about/.test(overview) && /One row is/.test(overview), 'overview says what the data is about')
  for (const [tab, name] of [['data', '09-quality'], ['insights', '10-insights'], ['model', '11-model'], ['downloads', '12-downloads']]) {
    await page.goto(`${args.url}/runs/${run}/overview`)
    await settled(page)
    await page.getByRole('navigation', { name: 'Results' }).locator(`a[href$="/${tab}"]`).click()
    await settled(page)
    await shot(page, name)
    const body = await textOf(page)
    if (tab === 'model') {
      check(/better than having no model/.test(body), 'model tab says in words how the model compares with having none')
      check(/How they were tested/.test(body) && /Know before you use them/.test(body), 'model tab says how it was tested and what to know first')
    }
    if (tab === 'data') check(body.includes('120') && body.includes('18'), 'quality tab shows merged and held-back rows')
    if (tab === 'insights') check(await count(page.locator('main svg.marks')) > 0, 'charts are drawn')
    if (tab === 'downloads') {
      const name = await downloadModel(page, run)
      check(body.includes(name), `the page lists the downloaded file as ${name}`)
    }
  }
  await page.goto(args.url)
  await page.waitForURL(/\/ask$/)
  check(true, 'with a project, the home page is Ask Luna')
  const { project_id: project, dataset_version_id: version } = await (await context.request.get(`${args.url}/api/v1/runs/${run}`)).json()
  return { run, project, version }
}

/** Downloads the first model on the page and returns its name there. The saved file also says which run it is from. */
async function downloadModel(page, run) {
  const [got] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: /^Download / }).first().click()])
  const saved = got.suggestedFilename()
  const [, name] = saved.match(new RegExp(`^${run.slice(0, 8)}-dataflowai-(model-[a-z-]+\\.zip)$`)) ?? []
  check(Boolean(name), `the model is downloaded as ${saved}, named after its run and kind`)
  check(readFileSync(await got.path()).subarray(0, 2).toString() === 'PK', `${saved} is a zip file`)
  return name
}

/** Fill the form the way an analyst would, from the fixture's own contract. */
async function describe(page) {
  const { data_contract: data, prediction_contract: goal } = contract
  await page.getByLabel('Column that identifies one event').selectOption(data.event_id_column)
  await page.getByLabel('Column that orders repeats').selectOption(data.order_column)
  for (const [column, order] of Object.entries(data.date_order)) await choose(page, `Day and month order of ${column}`, order === 'day_first' ? 'Day first' : 'Month first')
  await page.getByText('Units for numbers (optional)').click()
  for (const [column, unit] of Object.entries(data.units)) await page.getByLabel(column, { exact: true }).fill(unit)

  await page.getByRole('radio', { name: 'Describe it and predict an outcome' }).check()
  await page.getByLabel('Outcome to predict').selectOption(goal.target_column)
  await page.getByLabel('One prediction is about').fill(goal.prediction_unit)
  await page.getByLabel('Value that means yes').fill(goal.positive_label)
  await page.getByLabel('When the prediction is made').selectOption(goal.prediction_time_column)
  await page.getByLabel('Days until the outcome is known').fill(String(goal.horizon_days))
  for (const column of goal.feature_columns) await choose(page, `Is ${column} known at prediction time?`, 'Known')
  await page.getByLabel('Related records share').selectOption(goal.group_column)
  await page.getByLabel(/^Missing a/).fill(String(goal.cost_false_negative))
  await page.getByLabel('A false alarm').fill(String(goal.cost_false_positive))
}

const choose = (page, group, option) => page.getByRole('group', { name: group, exact: true }).getByRole('radio', { name: option, exact: true }).check()

/** Next month's file, with the same setup and a comparison. */
async function nextPeriod({ run }) {
  const page = await newPage()
  await page.goto(`${args.url}/runs/${run}/overview`)
  await page.getByRole('link', { name: 'Run again on a new file' }).click()
  await page.getByRole('heading', { name: 'Run again on a new file' }).waitFor()
  await page.locator('input[type=file]').setInputFiles(file('invoices_next.csv'))
  await page.getByText('Say what one event is').waitFor({ timeout: 60000 })
  await page.getByLabel('Outcome to predict').waitFor()
  check(await page.getByLabel('Outcome to predict').inputValue() === contract.prediction_contract.target_column, 'the next run starts from the earlier setup')
  check(await page.getByLabel('Compare the results with the earlier run').isChecked(), 'comparison is on by default')
  await settled(page)
  await shot(page, '13-run-again')
  await page.getByRole('button', { name: 'Start the run' }).click()
  const next = await runId(page)
  await finished(page)
  await page.goto(`${args.url}/runs/${next}/changes`)
  await page.getByText('Compared with the run on').waitFor()
  await settled(page)
  await shot(page, '14-changes')
  const body = await textOf(page)
  check(/Earlier/.test(body) && /Totals to check against your system/.test(body), 'changes compares the rows and totals with the earlier period')
  check(/Passed|Did not pass/.test(await page.getByRole('region', { name: 'Model result in both runs' }).innerText()), 'changes compares the model with the earlier one')
}

/** Nobody said what a row is or what to predict, so nothing may be merged or trained. */
async function unknownFile({ project }) {
  const page = await newPage()
  await page.goto(`${args.url}/projects/${project}`)
  await page.locator('input[type=file]').setInputFiles(file('field_notes.csv'))
  await fileRow(page, 'field_notes.csv').getByRole('button', { name: 'Describe this data' }).click({ timeout: 60000 })
  const run = await runId(page)
  await finished(page)
  await page.goto(`${args.url}/runs/${run}/overview`)
  await settled(page)
  await shot(page, '15-descriptive')
  const overview = await textOf(page)
  check(/Your findings are ready/.test(overview) && !/(model is|models are) ready/.test(overview), 'a file without a stated goal gets findings and no model')
  await page.goto(`${args.url}/runs/${run}/model`)
  await settled(page)
  await shot(page, '16-no-model')
  check(/No model was asked for/.test(await textOf(page)), 'its model page says that no model was asked for')
  check(await count(page.getByRole('link', { name: 'See what this data can predict' })) === 1, 'its model page leads to what the data can predict')
}

/** Keep a result for the organization, then fix this run's plan as a workflow. */
async function keepAndRepeat({ run }) {
  const page = await newPage()
  const name = `Invoice model ${Date.now() % 1e6}`
  await page.goto(`${args.url}/runs/${run}/downloads`)
  await page.getByRole('button', { name: 'Save Model for your organization' }).first().click()
  await page.getByRole('dialog').getByLabel('Name').fill(name)
  await page.getByRole('dialog').getByRole('button', { name: 'Save', exact: true }).click()
  await page.getByRole('dialog').waitFor({ state: 'detached' })
  await page.goto(`${args.url}/settings`)
  await page.getByText(name).first().waitFor()
  check(true, 'a saved result appears under Settings')
  await settled(page)
  await shot(page, '17-settings-saved')

  await page.goto(`${args.url}/runs/${run}/plan`)
  await page.getByRole('link', { name: 'Keep as a workflow' }).click()
  await page.getByRole('dialog').getByLabel('Name').fill(name)
  await page.getByRole('button', { name: 'Create workflow' }).click()
  await page.waitForURL(/\/workflows\/[0-9a-f-]{36}/)
  await page.getByRole('button', { name: 'Publish' }).click()
  await page.getByRole('link', { name: 'Start a run' }).first().waitFor()
  check(true, 'a run can be kept as a workflow and published')
  await settled(page)
  await shot(page, '18-workflow')
}

/** What each person may see and do. The server enforces this; here we check that the page agrees. */
async function otherPeople({ run }) {
  const opens = { Viewer: [], Developer: ['system', 'audit'], Admin: ['system', 'audit', 'people', 'settings'] }
  for (const [who, pages] of Object.entries(opens)) {
    const own = await newContext()
    const page = await newPage(own)
    await signIn(page, people[who])
    await page.goto(`${args.url}/runs/${run}/overview`)
    await settled(page)
    if (who === 'Viewer') {
      check(await page.getByRole('link', { name: 'Run again on a new file' }).count() === 0, 'a viewer cannot start runs')
      check(await page.getByRole('button', { name: 'New project' }).count() === 0, 'a viewer cannot create projects')
      await shot(page, '19-viewer')
    }
    const offers = async (name) => await page.getByRole('navigation', { name: 'Set up' }).getByRole('link', { name }).count() > 0
    check(await offers('People') === (who === 'Admin'), `${who}: only admins are offered People`)
    check(await offers(/^System/) === (who !== 'Viewer'), `${who}: only developers and admins are offered System`)
    for (const path of pages) {
      await page.goto(`${args.url}/${path}`)
      await settled(page)
      await shot(page, `20-${who.toLowerCase()}-${path}`)
      check(await count(page.locator('main h1')) === 1 && !/Your role cannot/.test(await textOf(page)), `${path} opens for the ${who.toLowerCase()}`)
    }
    await page.goto(args.url)
    await page.getByRole('button', { name: 'Sign out' }).first().click()
    await page.getByRole('heading', { name: 'Sign in' }).waitFor()
    check((await own.request.get(`${args.url}/api/v1/session`)).status() === 401, `${who} is signed out on the server too`)
    await own.close()
  }
  const other = await newContext()
  const page = await newPage(other)
  await setUp(page, `Second ${tag}`)
  await page.goto(`${args.url}/runs/${run}/overview`)
  await settled(page)
  await shot(page, '21-other-organization')
  check(!(await page.locator('body').innerText()).includes('invoices.csv'), 'another organization cannot open the run')
  await other.close()
}

/** Admins set up connections, skills, plugins and the model; developers use what is there. */
async function whoSetsUp() {
  const setUps = { integrations: ['button', 'Add a connection'], skills: ['link', 'Add a skill'], plugins: ['button', 'Install a plugin'] }
  for (const who of ['Developer', 'Admin']) {
    const own = await newContext()
    const page = await newPage(own)
    await signIn(page, people[who])
    for (const [path, [role, name]] of Object.entries(setUps)) {
      await page.goto(`${args.url}/${path}`)
      await settled(page)
      await shot(page, `22-${who.toLowerCase()}-${path}`)
      check(await count(page.getByRole(role, { name }), who === 'Admin') > 0 === (who === 'Admin'), `${who}: only admins are offered “${name}”`)
    }
    await page.goto(`${args.url}/ask`)
    await page.getByText(/No language model is connected/).first().waitFor()
    await shot(page, `23-${who.toLowerCase()}-ask`)
    check(await count(page.getByRole('link', { name: 'Open model settings' }), who === 'Admin') > 0 === (who === 'Admin'), `${who}: without a model, only an admin is sent to its settings`)
    await own.close()
  }
}

/** Inspections of machines that never existed. Shaking, heat and age make a repair likely, so there is something to learn. */
function machines(count = 1500) {
  let seed = 20260101
  const random = () => { seed = (seed * 48271) % 2147483647; return seed / 2147483647 } // the same file every time
  const around = (middle, spread) => middle + spread * (random() + random() + random() + random() - 2) * 1.7
  const rows = [['machine_id', 'checked_on', 'site', 'age_months', 'temperature', 'vibration', 'needs_repair']]
  for (let i = 0; i < count; i++) {
    const day = new Date(Date.UTC(2024, 0, 1) + Math.floor((i * 600) / count) * 86400000).toISOString().slice(0, 10)
    const [age, heat, shaking] = [Math.floor(random() * 120), around(70, 8), around(4, 1.2)]
    const odds = -1.3 + 1.8 * ((shaking - 4) / 1.2) + 1.2 * ((heat - 70) / 8) + (age > 60 ? 0.9 : -0.5)
    rows.push([`M-${String(i).padStart(5, '0')}`, day, ['North', 'Harbor', 'Mill'][Math.floor(random() * 3)], age, heat.toFixed(1), shaking.toFixed(2), random() < 1 / (1 + Math.exp(-odds)) ? 'yes' : 'no'])
  }
  return rows
}

/** Someone who is no data scientist: what can this file predict, train two models, compare them, take one home. */
async function chooseModels() {
  const page = await workspace(`Machines ${tag}`)
  await uploadTable(page, 'machines.csv', machines())
  await fileRow(page, 'machines.csv').getByRole('link', { name: 'Build models' }).click()
  await page.waitForURL(/\/models\?dataset=/)
  const ideasAt = page.url().slice(args.url.length)
  const start = page.getByRole('button', { name: 'See what it can predict' })
  const ideas = page.getByRole('heading', { name: 'What this data can support' })
  await start.or(ideas).first().waitFor({ timeout: 120000 })
  if (await start.isVisible()) await start.click()
  await ideas.waitFor({ timeout: 120000 })
  await settled(page)
  await shot(page, '24-model-ideas')
  const goal = page.getByRole('button', { name: /^Choose models for .*needs repair/ })
  check(await count(goal) === 1, 'the file’s real goal is offered in plain words')
  await goal.first().click()
  const pick = (name) => page.getByRole('checkbox', { name: new RegExp(`^${name}`) })
  await pick('Weighted score').check()
  await pick('Neural network').check()
  await pick('Forest of decision trees').uncheck() // ticked beforehand, together with the weighted score
  await shot(page, '25-choose-models')
  await page.getByRole('button', { name: 'Train 2 models' }).click()

  const run = await runId(page)
  const working = page.getByRole('list', { name: 'Models being trained' })
  const listed = await working.getByText('Neural network').waitFor({ timeout: 180000 }).then(() => true, () => false) // gone once training ends
  check(listed && await count(working.getByText('Weighted score')) === 1, 'both chosen models are listed while they are trained')
  await shot(page, '26-training')
  const verdict = page.getByRole('heading', { name: /better than having no model|No model was good enough|not enough to learn from/ })
  await verdict.waitFor({ timeout: 900000 })
  check(/better than having no model/.test(await verdict.innerText()), 'a model learns what the file holds')
  const card = (name) => page.getByRole('article').filter({ has: page.getByRole('heading', { name, exact: true }) })
  for (const name of ['Weighted score', 'Neural network']) check(await count(card(name)) === 1, `${name} has a card to compare`)
  check(await count(page.getByText('Luna recommends this one')) === 1, 'one of the models is recommended')
  await page.getByRole('button', { name: /^Download / }).first().waitFor({ timeout: 300000 })
  await settled(page)
  await shot(page, '27-models-compared')
  const [offered] = (await page.getByRole('button', { name: /^Download / }).first().innerText()).match(/Weighted score|Neural network/) ?? []
  const name = await downloadModel(page, run)
  check(name === { 'Weighted score': 'model-linear.zip', 'Neural network': 'model-neural.zip' }[offered], `${name} is the file of “${offered}”`)

  await page.goto(args.url + ideasAt)
  await page.getByRole('heading', { name: 'Trained before' }).waitFor()
  check(await count(page.locator(`main a[href="/runs/${run}/model"]`)) === 1, 'the trained models are listed under Models')
  await fits(page, { 'model ideas': ideasAt, 'compared models': `/runs/${run}/model` })
}

/** From a finding to a dashboard, and to its report. */
async function keepFinding({ run }) {
  const page = await newPage()
  await page.goto(`${args.url}/runs/${run}/insights`)
  const add = page.getByRole('button', { name: /^Add “.*” to a dashboard$/ }).first()
  await add.waitFor()
  const findings = await page.getByRole('article').getByRole('heading', { level: 3 }).allInnerTexts()
  const technical = findings.filter((f) => f.split(' ').length < 3 || /[a-z]_[a-z]|correlation|p-value|quantile|coefficient/i.test(f))
  check(technical.length === 0, `${findings.length} findings are sentences in plain words${technical.length ? `, but not: ${technical.join(' | ')}` : ''}`)
  await add.click()
  const name = `Invoices to watch ${tag}`
  const dialog = page.getByRole('dialog')
  const save = dialog.getByRole('button', { name: 'Add the chart' })
  await save.waitFor()
  const existing = dialog.getByLabel('Dashboard', { exact: true })
  if (await existing.count()) await existing.selectOption('new')
  await dialog.getByLabel('Name of the new dashboard').fill(name)
  await save.click()
  await dialog.getByRole('link', { name: 'Open the dashboard' }).click()
  await page.waitForURL(/\/dashboards\/[0-9a-f-]{36}$/)
  const board = page.url().slice(args.url.length)
  await page.getByRole('heading', { level: 1, name }).waitFor()
  await page.getByText(/^Data of .* from invoices/).first().waitFor({ timeout: 120000 })
  await page.locator('main svg.marks').first().waitFor()
  check(true, 'the chart is drawn on the dashboard, with the date and file of its data')
  const title = (await page.getByRole('article').getByRole('heading', { level: 3 }).first().innerText()).trim()
  await settled(page)
  await shot(page, '28-dashboard')

  await page.getByRole('link', { name: 'Report', exact: true }).click()
  await page.waitForURL(/\/dashboards\/[0-9a-f-]{36}\/report$/)
  await page.getByRole('heading', { level: 1, name }).waitFor()
  for (const part of ['Summary', 'Charts', 'Quality of the data', 'Appendix: how this was worked out']) check(await count(page.getByRole('heading', { level: 2, name: part })) === 1, `the dashboard’s report has the part “${part}”`)
  check(await count(page.getByRole('listitem').filter({ hasText: title })) > 0, 'the report’s summary says what the chart shows')
  check(await count(page.getByRole('button', { name: 'Print or save as PDF' })) === 1, 'the report can be printed')
  await settled(page)
  await shot(page, '29-dashboard-report')
  await page.goto(`${args.url}/dashboards`)
  await page.getByRole('link', { name }).waitFor()
  await fits(page, { dashboard: board, 'dashboard report': `${board}/report` })
}

/** Where the time went, for the analyst who started the run. */
async function timeline({ run }) {
  const page = await newPage()
  await page.goto(`${args.url}/runs/${run}/plan`)
  await page.getByRole('navigation', { name: 'This run' }).getByRole('link', { name: 'Timeline' }).click()
  await page.waitForURL(/\/timeline$/)
  const steps = page.getByRole('figure').getByRole('listitem').and(page.locator('[aria-label]'))
  await steps.first().waitFor()
  const drawn = await steps.count()
  check(drawn >= 5, `the timeline draws ${drawn} steps`)
  await shot(page, '30-timeline')
  await choose(page, 'Show the timeline as', 'Table')
  const table = page.getByRole('region', { name: 'Time spent in each step' })
  await table.waitFor()
  check(await count(table.getByRole('row')) > drawn, 'the same steps can be read as a table')
  check(await page.getByRole('link', { name: 'Open this run in Temporal' }).count() === 0, 'an analyst is not sent to Temporal')
}

/** What a developer sees of the installation, and the way to Temporal for those who may use it. */
async function systemPage(made) {
  const own = await newContext()
  const page = await newPage(own)
  await signIn(page, people.Developer)
  await page.goto(`${args.url}/operations`)
  await page.waitForURL(/\/system$/)
  check(true, 'the earlier address of the System page still works')
  await page.getByRole('heading', { level: 1, name: 'System' }).waitFor()
  await page.getByRole('region', { name: 'The parts of this installation' }).waitFor()
  await settled(page)
  await shot(page, '31-system')
  for (const part of ['Alerts', 'Parts', 'Work in line', 'Right now', 'Space and updates', 'History', 'Workers', 'Temporal']) check(await count(page.getByRole('heading', { level: 2, name: part, exact: true })) === 1, `System shows “${part}”`)
  check(await count(page.getByRole('region', { name: 'The parts of this installation' }).getByRole('row')) > 3, 'System lists the parts with their state')

  const { temporal } = await (await own.request.get(`${args.url}/api/v1/system`)).json()
  const links = page.getByRole('link', { name: 'Open Temporal' })
  if (temporal === 'open') {
    const answer = await own.request.get(new URL(await links.first().getAttribute('href'), args.url).href)
    check(answer.ok() && new URL(answer.url()).pathname.startsWith('/temporal'), 'a developer’s link to Temporal opens its dashboard')
    if (made) {
      await page.goto(`${args.url}/runs/${made.run}/timeline`)
      const link = page.getByRole('link', { name: 'Open this run in Temporal' })
      await link.waitFor()
      check((await link.getAttribute('href')).endsWith(`/workflows/run-${made.run}`), 'a run’s timeline leads a developer to that run in Temporal')
    }
  } else {
    console.log(`note  the link to Temporal was not tried: it is “${temporal}” for this organization (only the first one on a stack has it)`)
    check(await links.count() === 0 && /only the organization that runs the installation can open it|turned off in this installation/.test(await textOf(page)), 'without access to Temporal, System says why and offers no link')
    const back = `${args.url}/system?temporal=refused`
    const refused = await own.request.get(`${args.url}/temporal/`, { maxRedirects: 0 })
    const to = new URL(refused.headers().location ?? '', `${args.url}/temporal/`).href
    check(refused.status() === 302 && to === back, `opening Temporal’s address without access leads back to System (${refused.status()}, ${to})`)
    await page.goto(back)
    await page.getByText('Temporal’s dashboard did not open.').waitFor()
    check(true, 'System says why Temporal did not open')
  }
}

/** Two files that share a key become one table, which is then checked like any other file. */
async function combineFiles() {
  const page = await workspace(`Orders ${tag}`)
  const pad = (n) => String(n).padStart(3, '0')
  const customers = Array.from({ length: 40 }, (_, i) => [`C-${pad(i)}`, ['North', 'South', 'East'][i % 3], i % 4 ? 'Small' : 'Large'])
  const orders = Array.from({ length: 240 }, (_, i) => [`O-${pad(i)}`, i % 20 === 19 ? `X-${pad(i)}` : `C-${pad((i * 7) % 40)}`, (20 + ((i * 37) % 900) + 0.5).toFixed(2), `2025-${String((i % 12) + 1).padStart(2, '0')}-${String((i % 28) + 1).padStart(2, '0')}`])
  const known = orders.filter(([, customer]) => customer.startsWith('C-')).length
  await uploadTable(page, 'orders.csv', [['order_id', 'customer_id', 'amount', 'ordered_on'], ...orders])
  await uploadTable(page, 'customers.csv', [['customer_id', 'region', 'segment'], ...customers])
  await page.getByRole('button', { name: 'Combine files' }).click()
  const dialog = page.getByRole('dialog')
  const use = dialog.getByRole('button', { name: 'Use this' }).first()
  await use.or(dialog.getByText(/nothing is suggested|Suggestions are not available/)).first().waitFor({ timeout: 120000 })
  const suggested = await use.isVisible()
  check(suggested, 'the two files are suggested as belonging together')
  await shot(page, '32-combine')
  if (suggested) await use.click()
  else { // by hand, so that a missing suggestion does not hide the rest
    await dialog.getByLabel('Start with').selectOption({ label: 'orders.csv' })
    await dialog.getByLabel('Add', { exact: true }).selectOption({ label: 'customers.csv' })
    await dialog.getByLabel('Column in orders.csv').selectOption('customer_id')
    await dialog.getByLabel('holds the same values as, in customers.csv').selectOption('customer_id')
  }
  await dialog.getByRole('button', { name: 'Preview the result' }).click()
  const make = dialog.getByRole('button', { name: 'Make the combined file' })
  await make.waitFor({ timeout: 120000 })
  await shot(page, '33-combine-preview')
  const facts = (await dialog.innerText()).replace(/\s+/g, ' ')
  check(facts.includes('240 rows and 6 columns in the result'), 'the preview says how large the combined file will be')
  check(facts.includes(`${known} of 240 rows have a match`) && facts.includes(`${240 - known} rows without a match are kept`), 'the preview counts the rows with and without a match')
  const name = `Orders with customers ${tag}`
  await dialog.getByLabel('Name of the combined file').fill(name)
  await make.click()
  await dialog.getByRole('button', { name: 'Done', exact: true }).click({ timeout: 120000 })
  await fileRow(page, name).waitFor({ timeout: 90000 })
  await fileRow(page, name).getByText('Combined from orders.csv version 1 and customers.csv version 1').waitFor()
  check(true, 'the combined file is ready to use and says what it was made from')
  await settled(page)
  await shot(page, '34-combined')
  await fits(page, { 'combined files': page.url().slice(args.url.length) })
}

/** After the first run Luna has learned something, and shows what and from where. */
async function memory() {
  const page = await newPage()
  const saved = page.locator('main .mem-open')
  for (const end = Date.now() + 120000; ;) { // saved just after a run ends
    await page.goto(`${args.url}/memory`)
    await page.getByRole('heading', { level: 1, name: 'Memory' }).waitFor()
    await settled(page)
    if (await saved.count() || Date.now() > end) break
    await page.waitForTimeout(3000)
  }
  const texts = await saved.allInnerTexts()
  check(texts.length > 0, `Luna remembers ${texts.length} things after the first runs`)
  check(!texts.some((t) => /LUNA-CANARY|@example\.invalid|CUST-\d/.test(t)), 'no value from the data is in the memories')
  await shot(page, '35-memory')
  await saved.first().click()
  const sheet = page.getByRole('dialog')
  await sheet.getByRole('heading', { name: 'Learned from' }).waitFor()
  check(await count(sheet.getByRole('link', { name: /\.csv, version \d/ })) > 0, 'a memory links to the run it was learned from')
  await shot(page, '36-memory-sheet')
  await sheet.getByRole('button', { name: 'Close', exact: true }).click()
  await page.getByRole('searchbox', { name: 'Search memories by meaning' }).fill(texts[0].slice(0, 80))
  await page.getByText(/^\d+ match(es)?, closest first/).waitFor({ timeout: 30000 })
  check((await saved.allInnerTexts()).includes(texts[0]), 'searching for a memory finds it')
}

/** Opens each page at three widths: nothing may scroll sideways, and each page has one heading. */
async function fits(page, paths) {
  for (const [width, height] of [[1440, 900], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height })
    for (const [name, path] of Object.entries(paths)) {
      await page.goto(args.url + path)
      await settled(page)
      await shot(page, `w${width}-${name.replaceAll(' ', '-')}`)
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
      check(wide <= 0, `${name} fits ${width}px${wide > 0 ? ` (over by ${wide}px)` : ''}`)
      check(await count(page.locator('main h1')) === 1, `${name} has one page heading at ${width}px`)
    }
  }
}

async function everyWidth({ run, project, version }) {
  const ofRun = Object.fromEntries(['plan', 'overview', 'insights', 'model', 'downloads', 'timeline', 'activity', 'report'].map((tab) => [`run ${tab}`, `/runs/${run}/${tab}`]))
  await fits(await newPage(), {
    ask: '/ask', project: `/projects/${project}`, 'new run': `/projects/${project}/new-run`, models: `/models?dataset=${version}`, runs: '/runs', ...ofRun, dashboards: '/dashboards',
    workflows: '/workflows', memory: '/memory', integrations: '/integrations', skills: '/skills', plugins: '/plugins', settings: '/settings',
  })
}

/** The pages that only some roles have. */
async function adminWidths() {
  const page = await newPage(await newContext())
  await signIn(page, people.Admin)
  await fits(page, { system: '/system', people: '/people', audit: '/audit' })
}

/** One failure does not hide the others. What a step opened is closed when it ends, because memory is short. */
function step(name, work) {
  const mine = { contexts: [], pages: [] }
  return opened.run(mine, async () => {
    try {
      return await work()
    } catch (error) {
      check(false, `${name} stopped: ${error.message.split('\n').slice(0, 4).join(' ')}`)
      for (const [i, page] of mine.pages.entries()) if (!page.isClosed()) await shot(page, `failure-${name}-${i}`).catch(() => {})
    } finally {
      for (const each of [...mine.pages, ...mine.contexts]) await each.close().catch(() => {})
    }
  })
}

/** Runs the steps side by side, at most three at a time. Each has one page open at any moment. */
async function sideBySide(steps) {
  const left = [...steps]
  const next = async () => { for (let work; (work = left.shift());) await work() }
  await Promise.all([next(), next(), next()])
}

if (await step('accounts', accounts)) {
  const made = await step('journey', async () => journey(await newPage()))
  const onTheRun = [everyWidth, nextPeriod, unknownFile, keepFinding, memory, timeline, keepAndRepeat, otherPeople, whoSetsUp]
  const onTheirOwn = [chooseModels, combineFiles, systemPage, adminWidths]
  if (!made) check(false, `not tried, because the journey left no finished run: ${onTheRun.map((part) => part.name).join(', ')}`)
  await sideBySide([...onTheirOwn, ...(made ? onTheRun : [])].map((part) => () => step(part.name, () => part(made))))
}
await browser.close()
console.log(problems.length ? `\n${problems.length} problem(s)` : '\nAll browser checks passed')
process.exit(problems.length ? 1 : 0)
