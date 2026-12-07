
import { parse as parseToml } from 'smol-toml'

export function monthDays(month) {
  const [year, m] = month.split('-').map(Number)
  return new Date(Date.UTC(year, m, 0)).getUTCDate()
}
const ISO_WEEKDAYS = ['Montag','Dienstag','Mittwoch','Donnerstag','Freitag','Samstag','Sonntag']
export function formatWeekdays(days) {
  return [...days].sort((a,b) => a-b).map(day => ISO_WEEKDAYS[day-1] || `Ungültiger Wochentag ${day}`).join(', ')
}
export function expandRules(month, rules) {
  const [year, m] = month.split('-').map(Number), days = monthDays(month), entries = []
  for (let day = 1; day <= days; day++) {
    const weekday = new Date(Date.UTC(year, m - 1, day)).getUTCDay() || 7
    for (const rule of rules) if (rule.weekdays.includes(weekday)) entries.push({ day, role: rule.role, km: rule.km ?? 0, generated: true })
  }
  return entries
}
export function validateEntries(month, entries) {
  const issues = [], days = new Set()
  if (!entries.length) issues.push('Füge mindestens einen Termin hinzu.')
  if (entries.length > 21) issues.push(`Es gibt ${entries.length} Termine. Entferne ${entries.length - 21}, damit höchstens 21 übrig bleiben.`)
  entries.forEach((entry, i) => {
    if (!Number.isInteger(entry.day) || entry.day < 1 || entry.day > monthDays(month)) issues.push(`Termin ${i + 1}: Der Tag muss zwischen 1 und ${monthDays(month)} liegen.`)
    if (days.has(entry.day)) issues.push(`Der Tag ${entry.day} ist mehrfach eingetragen. Ändere oder entferne einen der Termine.`)
    days.add(entry.day)
    if (typeof entry.role !== 'string' || !entry.role.trim()) issues.push(`Termin ${i + 1}: Gib eine Rolle als Text an.`)
    if (!Number.isInteger(entry.km) || entry.km < 0) issues.push(`Termin ${i + 1}: Die Kilometerzahl muss eine nicht negative ganze Zahl sein.`)
  })
  return issues
}
export function validateMonthlyData(month, data) {
  const issues = []
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) issues.push('Der Monat muss im Format JJJJ-MM angegeben werden.')
  if (!Number.isInteger(data.wage) || data.wage < 0) issues.push('Der Gesamtbetrag muss eine nicht negative ganze Zahl sein.')
  if (data.purpose !== undefined && typeof data.purpose !== 'string') issues.push('Der Zweck muss Text sein.')
  if (Array.isArray(data.entries)) {
    data.entries.forEach((entry, i) => {
      if (entry.purpose !== undefined && typeof entry.purpose !== 'string') issues.push(`Termin ${i + 1}: Der Zweck muss Text sein.`)
    })
  }
  return [...issues, ...validateEntries(month, data.entries || [])]
}
export function parseMonthlyToml(text, month, { validate = true } = {}) {
  let data
  try { data = parseToml(text) }
  catch (error) { throw new Error(`TOML-Syntaxfehler: ${error.message}`) }
  if (!data || Array.isArray(data) || typeof data !== 'object') throw new Error('Die TOML-Datei muss eine Tabelle enthalten.')
  const work = data.work === undefined ? [] : data.work
  if (!Array.isArray(work)) throw new Error("'work' muss aus TOML-Tabellen bestehen.")
  const entries = work.map((entry, index) => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) throw new Error(`Termin ${index + 1} muss eine TOML-Tabelle sein.`)
    return { day: entry.day, role: typeof entry.role === 'string' ? entry.role.trim() : entry.role, km: entry.km === undefined ? 0 : entry.km, purpose: typeof entry.purpose === 'string' ? entry.purpose.trim() : entry.purpose }
  })
  const parsed = { wage: data.wage, purpose: typeof data.purpose === 'string' ? data.purpose.trim() : data.purpose === undefined ? '' : data.purpose, entries }
  if (validate) {
    const issues = validateMonthlyData(month, parsed)
    if (issues.length) throw new Error(issues.join('\n'))
  }
  return parsed
}
export function toMonthlyToml(month, wage, entries, purpose = '') {
  const lines = [`wage = ${wage}`]
  if (purpose?.trim()) lines.push(`purpose = ${JSON.stringify(purpose.trim())}`)
  for (const e of [...entries].sort((a,b) => a.day - b.day)) {
    lines.push('', '[[work]]', `day = ${e.day}`, `role = ${JSON.stringify(e.role.trim())}`)
    if (e.km !== 0 && e.km !== undefined && e.km !== null) lines.push(`km = ${e.km}`)
    if (e.purpose?.trim()) lines.push(`purpose = ${JSON.stringify(e.purpose.trim())}`)
  }
  return lines.join('\n') + '\n'
}
export function toProfileToml(p) {
  const q = JSON.stringify
  const str = value => q(value ?? '')
  const lines = ['[person]', `name = ${str(p.name)}`, `social_insurance_number = ${str(p.social_insurance_number)}`, `birth_date = ${str(p.birth_date)}`, `foreign_social_insurance_number = ${str(p.foreign_social_insurance_number)}`, `address = ${str(p.address)}`, '', '[organization]', `name = ${str(p.organization_name)}`, '', '[payment]', `iban = ${str(p.iban)}`, `bic = ${str(p.bic)}`, '', '[defaults]', `purpose = ${str(p.default_purpose)}`, '', '[checkboxes]', `activities = [${(p.activities || []).join(', ')}]`]
  for (const k of ['secondary_occupation','single_payer','cash_payment']) if (p[k] !== null && p[k] !== undefined) lines.push(`${k} = ${p[k]}`)
  lines.push('', '[role_tags]')
  for (const [k,v] of Object.entries(p.role_tags || {})) lines.push(`${/^[A-Za-z0-9_-]+$/.test(k) ? k : q(k)} = ${q(v)}`)
  for (const rule of p.recurring_events || []) lines.push('', '[[recurring_events]]', `weekdays = [${rule.weekdays.join(', ')}]`, `role = ${q(rule.role)}`, `km = ${Number(rule.km || 0)}`)
  return lines.join('\n') + '\n'
}

export function parseProfileToml(text) {
  const parsed = {name:'', social_insurance_number:'', foreign_social_insurance_number:'', birth_date:'', address:'', organization_name:'', iban:'', bic:'', default_purpose:'', activities:[], secondary_occupation:null, single_payer:null, cash_payment:null, role_tags:{}, recurring_events:[]}
  const sections = new Map()
  let section = '', recurring = null
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.replace(/\s+#.*$/, '').trim()
    if (!line) continue
    if (line === '[[recurring_events]]') { recurring = {weekdays:[], role:'', km:0}; parsed.recurring_events.push(recurring); section='recurring_events'; continue }
    const header = line.match(/^\[([a-z_]+)\]$/)
    if (header) { section=header[1]; sections.set(section, true); recurring=null; continue }
    const pair = line.match(/^((?:"[^"\\]*(?:\\.[^"\\]*)*")|[A-Za-z0-9_-]+)\s*=\s*(.*?)\s*$/)
    if (!pair) continue
    const [, key, value] = pair
    const readString = () => { try { return JSON.parse(value) } catch { return '' } }
    if (section === 'person' && key in parsed && typeof parsed[key] === 'string') parsed[key]=readString()
    else if (section === 'organization' && key === 'name') parsed.organization_name=readString()
    else if (section === 'payment' && (key === 'iban' || key === 'bic')) parsed[key]=readString()
    else if (section === 'defaults' && key === 'purpose') parsed.default_purpose=readString()
    else if (section === 'checkboxes' && key === 'activities') { try { parsed.activities=JSON.parse(value.replace(/\b(\d+)\b/g,'$1')) } catch {} }
    else if (section === 'checkboxes' && ['secondary_occupation','single_payer','cash_payment'].includes(key) && /^(true|false)$/.test(value)) parsed[key]=value==='true'
    else if (section === 'role_tags') { try { parsed.role_tags[JSON.parse(key)]=JSON.parse(value) } catch { try { parsed.role_tags[key]=JSON.parse(value) } catch {} } }
    else if (recurring && key === 'weekdays') { try { recurring.weekdays=JSON.parse(value) } catch {} }
    else if (recurring && key === 'role') recurring.role=readString()
    else if (recurring && key === 'km') recurring.km=Number(value)||0
  }
  return parsed
}

