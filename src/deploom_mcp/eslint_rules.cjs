// Use the same ESLint instance for file selection, diagnostics and per-file rules.
'use strict'
const path = require('node:path')
const { createHash } = require('node:crypto')
const { loadESLint } = require(path.resolve('node_modules/eslint'))
const sha = value => createHash('sha256').update(value).digest('hex')

function optionsHash(options) {
  // Reject lossy JSON conversions. Property order is significant for some plugins.
  function validate(value) {
    if (value === null || ['string', 'boolean'].includes(typeof value) || Number.isFinite(value)) return
    if (Array.isArray(value)) {
      for (const item of value) validate(item)
    } else if (value && typeof value === 'object' && [Object.prototype, null].includes(Object.getPrototypeOf(value))) {
      for (const item of Object.values(value)) validate(item)
    } else throw Error('Unsupported option')
  }
  validate(options)
  return sha(JSON.stringify(options))
}

function profile(rules) {
  if (!rules || typeof rules !== 'object' || Array.isArray(rules)) throw Error('Missing rules')
  const result = []
  for (const id of Object.keys(rules).sort()) {
    const value = rules[id]
    const [level, ...options] = Array.isArray(value) ? value : [value]
    const severity = typeof level === 'string' ? ['off', 'warn', 'error'].indexOf(level.toLowerCase()) : level
    if (![0, 1, 2].includes(severity)) throw Error('Unknown severity')
    if (severity) result.push([id, severity, optionsHash(options)])
  }
  return result
}

async function run() {
  const ESLint = await loadESLint()
  const eslint = new ESLint({ cache: false, cacheLocation: process.argv[2], overrideConfigFile: process.argv[3] || null })
  const results = await eslint.lintFiles(['.'])
  const profiles = new Map()
  const files = []
  for (const {filePath, errorCount, warningCount, fatalErrorCount, messages} of results) {
    const config = await eslint.calculateConfigForFile(filePath)
    const rules = profile(config.rules === undefined ? {} : config.rules)
    const key = sha(JSON.stringify(rules))
    if (!profiles.has(key)) profiles.set(key, rules)
    files.push({filePath, errorCount, warningCount, fatalErrorCount, profile: key,
      messages: messages.map(({ruleId, severity, fatal, line, column, message}) =>
        ({ruleId, severity, fatal, line, column, message: sha(message)}))})
  }
  process.stdout.write('\nDEPLOOM_ESLINT_REPORT=' + JSON.stringify({files, profiles: Object.fromEntries(profiles)}))
  process.exitCode = results.some(row => row.errorCount) ? 1 : 0
}

run().catch(() => { process.exitCode = 2 })
