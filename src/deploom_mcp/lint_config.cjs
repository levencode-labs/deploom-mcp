// Read literals from a pinned parser. Never import the project or evaluate its configuration.
'use strict'
const fs = require('node:fs')
const ts = require(process.argv[2])
const { text, recipe, path, entry } = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))
const parse = source => ts.createSourceFile('config.js', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS)
const file = parse(text)
const edits = []
const nl = text.includes('\r\n') ? '\r\n' : '\n'

function check(ok, code = 'UNSUPPORTED_SHAPE') {
  if (!ok) throw new Error(code)
}

function fields(node) {
  check(node && ts.isObjectLiteralExpression(node))
  const result = new Map()
  for (const p of node.properties) {
    check(ts.isPropertyAssignment(p) && (ts.isStringLiteral(p.name) || ts.isIdentifier(p.name)))
    check(!result.has(p.name.text), 'DUPLICATE_KEY')
    result.set(p.name.text, p)
  }
  return result
}

function textIs(node, value) {
  return node && ts.isStringLiteral(node) && node.text === value
}

function enabled(node) {
  return (ts.isStringLiteral(node) && ['error', 'warn'].includes(node.text))
    || (ts.isNumericLiteral(node) && ['1', '2'].includes(node.text))
}

function strings(node) {
  check(node && ts.isArrayLiteralExpression(node))
  return node.elements.map(x => ts.isStringLiteral(x) ? x.text : strings(x))
}

function edit(start, end, after, reason) {
  const before = text.slice(start, end)
  check(!/\/[*/]/.test(before), 'COMMENT_IN_EDIT')
  edits.push({ offset: Buffer.byteLength(text.slice(0, start)), line: file.getLineAndCharacterOfPosition(start).line + 1,
    before, after, reason })
}

function checkFragment(exportName) {
  const root = parse(entry)
  check(!root.parseDiagnostics.length, 'PARSE_ERROR')
  const imports = root.statements.filter(ts.isImportDeclaration)
  function localName(source, name) {
    const matches = imports.filter(s => textIs(s.moduleSpecifier, source))
    check(matches.length === 1, 'UNBOUND_FRAGMENT')
    const bindings = matches[0].importClause?.namedBindings
    check(bindings && ts.isNamedImports(bindings), 'UNBOUND_FRAGMENT')
    const found = bindings.elements.find(e => (e.propertyName ?? e.name).text === name)
    check(found && !found.isTypeOnly && !matches[0].importClause.isTypeOnly, 'UNBOUND_FRAGMENT')
    return found.name.text
  }
  const symbol = localName('./' + path, exportName)
  const rest = root.statements.filter(s => !ts.isImportDeclaration(s))
  check(rest.length === 1 && ts.isExportAssignment(rest[0]) && !rest[0].isExportEquals, 'UNBOUND_FRAGMENT')
  let value = rest[0].expression
  if (ts.isCallExpression(value)) {
    check(ts.isIdentifier(value.expression) && value.expression.text === localName('eslint/config', 'defineConfig')
      && value.arguments.length === 1, 'UNBOUND_FRAGMENT')
    value = value.arguments[0]
  }
  check(ts.isArrayLiteralExpression(value) && ts.isIdentifier(value.elements.at(-1) ?? value)
    && value.elements.at(-1).text === symbol && value.elements.filter(
    x => ts.isIdentifier(x) && x.text === symbol).length === 1, 'UNBOUND_FRAGMENT')
}

function exportedConfig() {
  const declarations = new Map()
  let target, plugin, namedExport
  for (const s of file.statements) {
    if (ts.isImportDeclaration(s)) {
      check(recipe === 'perfectionist' && !plugin && textIs(s.moduleSpecifier, 'eslint-plugin-perfectionist')
        && s.importClause?.name && !s.importClause.isTypeOnly && !s.importClause.namedBindings, 'UNBOUND_PLUGIN')
      plugin = s.importClause.name.text
      continue
    }
    let value
    if (ts.isVariableStatement(s)) {
      check((s.declarationList.flags & ts.NodeFlags.Const) && s.declarationList.declarations.length === 1)
      const d = s.declarationList.declarations[0]
      check(ts.isIdentifier(d.name) && d.initializer && !declarations.has(d.name.text) && d.name.text !== plugin)
      declarations.set(d.name.text, d.initializer)
      if (!s.modifiers?.some(m => m.kind === ts.SyntaxKind.ExportKeyword)) {
        check(ts.isStringLiteral(d.initializer) || ts.isObjectLiteralExpression(d.initializer))
        continue
      }
      namedExport = d.name.text
      value = d.initializer
    } else if (ts.isExportAssignment(s) && !s.isExportEquals) {
      value = s.expression
    } else {
      check(ts.isExpressionStatement(s) && ts.isBinaryExpression(s.expression)
        && s.expression.operatorToken.kind === ts.SyntaxKind.EqualsToken
        && s.expression.left.getText(file) === 'module.exports')
      value = s.expression.right
    }
    check(!target)
    target = ts.isIdentifier(value) ? declarations.get(value.text) : value
    check(target)
  }
  if (target && ts.isArrayLiteralExpression(target)) {
    check(target.elements.length === 1)
    target = target.elements[0]
  }
  if (entry !== null) {
    check(namedExport, 'UNBOUND_FRAGMENT')
    checkFragment(namedExport)
  } else check(!namedExport, 'UNBOUND_FRAGMENT')
  const root = fields(target)
  if (recipe === 'perfectionist') {
    const binding = fields(root.get('plugins')?.initializer).get('perfectionist')?.initializer
    check(plugin && binding && ts.isIdentifier(binding) && binding.text === plugin, 'UNBOUND_PLUGIN')
  }
  return root
}

function perfectionist(rules) {
  const supported = new Set(['maps', 'exports', 'objects', 'jsx-props', 'interfaces', 'union-types',
    'object-types', 'named-exports', 'named-imports', 'intersection-types', 'array-includes', 'enums', 'classes', 'imports'])
  for (const [name, field] of rules) {
    if (!name.startsWith('perfectionist/')) continue
    const rule = name.replace(/^perfectionist\/sort-/, '')
    check(supported.has(rule))
    const row = field.initializer
    check(ts.isArrayLiteralExpression(row) && row.elements.length === 2
      && enabled(row.elements[0]))
    const options = fields(row.elements[1])
    const opt = key => options.get(key)?.initializer
    check(!['ignoreCase', 'partitionByComment', 'newlinesBetween'].some(k => options.has(k)), 'CONFLICTING_OPTION')
    check(opt('ignore-case')?.kind === ts.SyntaxKind.TrueKeyword)
    const start = options.get('ignore-case').getStart(file)
    const indent = text.slice(text.lastIndexOf('\n', start - 1) + 1, start)
    check(/^ *$/.test(indent))
    const type = options.get('type')
    check(type && textIs(type.initializer, 'line-length') && textIs(opt('order'), 'asc'))
    const keys = [...options.keys()]
    const expected = ['order', 'type']
    if (rule === 'array-includes') {
      check(opt('spread-last')?.kind === ts.SyntaxKind.TrueKeyword)
      expected.push('spread-last')
    }
    expected.push('ignore-case')
    let end = opt('ignore-case').end
    let lines = ['ignoreCase: true', "type: 'line-length'"]
    let reason = 'RENAME_IGNORE_CASE'
    if (rule === 'array-includes') reason = 'REVIEW_SPREAD_PARTITIONS'
    if (rule === 'enums') {
      expected.push('partition-by-comment')
      check(opt('partition-by-comment')?.kind === ts.SyntaxKind.FalseKeyword)
      end = opt('partition-by-comment').end
      lines.push('partitionByComment: false')
      reason = 'RENAME_ENUM_OPTIONS'
    }
    if (rule === 'classes') {
      expected.push('groups')
      strings(opt('groups'))
    }
    if (rule === 'imports') {
      expected.push('newlines-between', 'groups')
      check(textIs(opt('newlines-between'), 'always'))
      const groups = [['object'], ['type', 'builtin', 'external'], ['internal-type', 'internal'],
        ['index', 'parent', 'unknown', 'siblings', 'index-type', 'parent-type', 'sibling-type']]
      check(JSON.stringify(strings(opt('groups'))) === JSON.stringify(groups), 'UNKNOWN_IMPORT_GROUPS')
      end = opt('groups').end
      lines.splice(1, 0, 'newlinesBetween: 1')
      lines.push(["groups: [", "  'ts-equals-import',", "  ['type-import', 'value-builtin', 'value-external'],",
        "  ['type-internal', 'value-internal'],", "  ['index', 'parent', 'sibling', 'unknown'],", ']'].join(nl + indent))
      reason = 'REVIEW_IMPORT_GROUPS_AND_SPACING'
    }
    check(keys.join('|') === expected.join('|'))
    edit(type.getStart(file), end, lines.join(',' + nl + indent), reason)
  }

  // Removing spread-last changes the line-length order enforced by sort-objects itself.
  const entries = [...rules.keys()]
  const first = entries.indexOf('perfectionist/sort-intersection-types')
  if (rules.has('perfectionist/sort-objects') && first >= 0
      && entries[first + 1] === 'perfectionist/sort-array-includes') {
    const left = rules.get(entries[first])
    const right = rules.get(entries[first + 1])
    const render = field => {
      const start = field.getStart(file)
      const offset = Buffer.byteLength(text.slice(0, start))
      const part = Buffer.from(field.getText(file))
      const i = edits.findIndex(e => e.offset >= offset && e.offset < offset + part.length)
      check(i >= 0)
      const [e] = edits.splice(i, 1)
      const pos = e.offset - offset
      return part.subarray(0, pos).toString() + e.after + part.subarray(pos + Buffer.byteLength(e.before)).toString()
    }
    const a = render(left)
    const b = render(right)
    const gap = text.slice(left.end, right.getStart(file))
    check(/^,\s*$/.test(gap))
    edit(left.getStart(file), right.end, b + gap + a, 'REVIEW_SPREAD_PARTITIONS_AND_RULE_ORDER')
    edits.sort((x, y) => x.offset - y.offset)
  }
}

function propose() {
  check(!file.parseDiagnostics.length, 'PARSE_ERROR')
  const root = exportedConfig()
  const rules = fields(root.get('rules')?.initializer)
  if (recipe === 'perfectionist') {
    perfectionist(rules)
  } else if (recipe === 'eslint') {
    const rule = rules.get('no-new-symbol')
    check(rule && enabled(rule.initializer))
    check(!rules.has('no-new-native-nonconstructor'), 'CONFLICTING_OPTION')
    edit(rule.name.getStart(file), rule.name.end, "'no-new-native-nonconstructor'", 'REVIEW_ADDITIONAL_BIGINT_CHECK')
  } else {
    check(recipe === 'stylelint')
    const plugins = strings(root.get('plugins')?.initializer)
    check(plugins.includes('stylelint-scss'))
    check(!plugins.includes('stylelint-a11y'), 'A11Y_ADAPTER_REQUIRED')
    const presets = ['stylelint-config-recommended', 'stylelint-config-css-modules', 'stylelint-config-prettier']
    check(JSON.stringify(strings(root.get('extends')?.initializer)) === JSON.stringify(presets), 'UNKNOWN_PRESETS')
    check(!root.has('overrides') && !root.has('customSyntax') && !rules.has('function-no-unknown')
      && !rules.has('scss/function-no-unknown'), 'CONFLICTING_OPTION')
    const start = root.get('rules').getStart(file)
    const indent = text.slice(text.lastIndexOf('\n', start - 1) + 1, start)
    check(/^ +$/.test(indent))
    const block = ['overrides: [', '  {', "    files: ['**/*.scss'],", "    customSyntax: 'postcss-scss',",
      '    rules: {', "      'function-no-unknown': null,", "      'scss/function-no-unknown': true,",
      '    },', '  },', '],', '']
    edit(start, start, block.join(nl + indent), 'REVIEW_SCSS_SYNTAX_AND_FUNCTION_RULE')
  }
  check(edits.length > 0 && edits.length <= 32, 'NO_SUPPORTED_EDIT')
  return { edits }
}

try {
  process.stdout.write(JSON.stringify(propose()))
} catch (error) {
  process.stdout.write(JSON.stringify({ error: /^[A-Z0-9_]+$/.test(error.message) ? error.message : 'UNSUPPORTED_SHAPE' }))
}
