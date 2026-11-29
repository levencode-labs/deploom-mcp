"""Reviewed source and complete check commands for independent recipient fixtures."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Case:
    package: str
    baseline: str
    target: str
    before: dict[str, str]
    after: dict[str, str]
    checks: tuple[tuple[str, ...], ...]
    held_failure: str
    alias_locks: bool = False
    held_lock: str = "after"
    held_sources: dict[str, str] = field(default_factory=dict)


NODE_TEST = (("node", "--test", "app.test.cjs"),)


def module_app(old, new, checks):
    return {"app.cjs": old, "app.test.cjs": checks}, {"app.cjs": new}


_VUE_SSR_V3 = """const {createSSRApp, h} = require('vue');
const {RouterView, createMemoryHistory, createRouter, useRoute} = require('vue-router');
const {renderToString} = require('vue/server-renderer');
module.exports = async (url) => {
  const router = createRouter({history: createMemoryHistory(), routes: [
    {path: '/article/:id', component: {setup: () => () => h('main', useRoute().params.id)}},
    {path: '/blocked', component: {setup: () => () => null}, beforeEnter() {throw new Error('denied');}},
  ]});
  router.onError(() => {});
  const app = createSSRApp({render: () => h(RouterView)}).use(router);
  await router.push(url);
  await router.isReady();
  return renderToString(app);
};
"""


CASES = {
    "jest-dom6-entrypoint": Case(
        "@testing-library/jest-dom", "5.17.0", "6.1.5",
        *module_app(
            "require('@testing-library/jest-dom/extend-expect');\n",
            "require('@testing-library/jest-dom');\n",
            """const assert = require('node:assert/strict');
const test = require('node:test');
test('the receipt component registers and evaluates its DOM matcher', () => {
  class Leaf {}
  const node = new Leaf();
  node.ownerDocument = {defaultView: {HTMLElement: Leaf, SVGElement: Leaf, Node: Leaf}};
  node.textContent = 'Balance: 45';
  const matchers = {};
  global.expect = {extend: (value) => Object.assign(matchers, value)};
  try {
    require('./app.cjs');
    assert.equal(matchers.toHaveTextContent.call({}, node, 'Balance: 45').pass, true);
    assert.equal(matchers.toHaveTextContent.call({}, node, 'Balance: 44').pass, false);
  } finally {
    delete global.expect;
  }
});
""",
        ), NODE_TEST, "ERR_PACKAGE_PATH_NOT_EXPORTED",
    ),
    "date-fns3-named-imports": Case(
        "date-fns", "2.30.0", "3.6.0",
        {
            "app.ts": """import dateText from 'date-fns/format';
import minutes from 'date-fns/differenceInMinutes';
const start = new Date(2021, 0, 2, 10, 0);
const end = new Date(2021, 0, 2, 10, 30);
console.log(dateText(start, 'yyyy-MM-dd HH:mm') + '/' + minutes(end, start));
""",
            "app.test.cjs": """const assert = require('node:assert/strict');
const test = require('node:test');
const {execFileSync} = require('node:child_process');
test('receipt output preserves the date label and minutes', () => {
  const build = execFileSync(process.execPath, ['node_modules/esbuild/bin/esbuild',
    'app.ts', '--bundle', '--platform=node', '--format=cjs'], {encoding: 'utf8'});
  const output = execFileSync(process.execPath, ['-'], {input: build, encoding: 'utf8'});
  assert.equal(output.trim(), '2021-01-02 10:00/30');
});
""",
        },
        {"app.ts": """import { format as dateText } from 'date-fns';
import { differenceInMinutes as minutes } from 'date-fns';
const start = new Date(2021, 0, 2, 10, 0);
const end = new Date(2021, 0, 2, 10, 30);
console.log(dateText(start, 'yyyy-MM-dd HH:mm') + '/' + minutes(end, start));
"""},
        (("node", "node_modules/typescript/bin/tsc", "--noEmit", "--module", "ESNext", "--moduleResolution",
          "Bundler", "--target", "ES2022", "--skipLibCheck", "--allowSyntheticDefaultImports", "false", "app.ts"), *NODE_TEST),
        "has no default export",
    ),
    "msw2-http-response": Case(
        "msw", "1.3.0", "2.13.4",
        {
            "app.mjs": """import {rest} from 'msw';
export const origin = 'http://127.0.0.1:1';
export const handler = rest.get(origin + '/parcel/:number', (req, res, ctx) => {
  const found = req.params.number === '7';
  return res(ctx.status(found ? 200 : 404), ctx.set('x-app', 'parcel'),
    ctx.json(found ? {deliverable: true} : {missing: true}));
});
""",
            "app.test.cjs": """const assert = require('node:assert/strict');
const test = require('node:test');
test('the parcel client receives matching successes, not found and unhandled responses', async () => {
  const {setupServer} = await import('msw/node');
  const {origin, handler} = await import('./app.mjs');
  const server = setupServer(handler);
  server.listen({onUnhandledRequest: 'error'});
  try {
    for (const [number, status, body] of [['7', 200, {deliverable: true}], ['8', 404, {missing: true}]]) {
      const response = await fetch(origin + '/parcel/' + number);
      assert.equal(response.status, status);
      assert.equal(response.headers.get('x-app'), 'parcel');
      assert.deepEqual(await response.json(), body);
    }
    await assert.rejects(fetch(origin + '/unhandled'));
  } finally {
    server.close();
  }
});
""",
        },
        {"app.mjs": """import {http, HttpResponse} from 'msw';
export const origin = 'http://127.0.0.1:1';
export const handler = http.get(origin + '/parcel/:number', ({params}) => {
  const found = params.number === '7';
  return HttpResponse.json(found ? {deliverable: true} : {missing: true},
    {status: found ? 200 : 404, headers: {'x-app': 'parcel'}});
});
"""},
        NODE_TEST, "does not provide an export named 'rest'",
    ),
    "prettier3-await-format": Case(
        "prettier", "2.8.8", "3.0.0",
        *module_app(
            """const cli = require('prettier');
module.exports = async (source) => cli.format(source, {parser: 'babel'}).trimEnd();
""",
            """const cli = require('prettier');
module.exports = async (source) => (await cli.format(source, {parser: 'babel'})).trimEnd();
""",
            """const assert = require('node:assert/strict');
const test = require('node:test');
const format = require('./app.cjs');
test('the adapter consumes text and propagates a parser error', async () => {
  assert.equal(await format('let total=7'), 'let total = 7;');
  await assert.rejects(format('let = {'), SyntaxError);
});
""",
        ),
        NODE_TEST, "trimEnd is not a function", alias_locks=True,
    ),
    "typescript6-baseurl-alias": Case(
        "typescript", "5.9.2", "6.0.3",
        {
            "tsconfig.json": """{"compilerOptions":{"baseUrl":".","module":"Node16","moduleResolution":"Node16","rootDir":".","paths":{"@local/*":["./src/*"]}},"files":["src/app.ts"]}
""",
            "src/app.ts": """import type {Amount} from 'src/model';
import type {Amount as AliasedAmount} from '@local/model';
const total: Amount & AliasedAmount = 40 + 2;
console.log('balance=' + total);
""",
            "src/model.ts": """export type Amount = number;
""",
            "app.test.cjs": """const assert = require('node:assert/strict');
const test = require('node:test');
const {execFileSync} = require('node:child_process');
test('typechecked app executes its emitted ledger output', () => {
  execFileSync(process.execPath, ['node_modules/typescript/bin/tsc', '-p', 'tsconfig.json',
    '--outDir', 'node_modules/.recipe-dist'], {stdio: 'inherit'});
  const output = execFileSync(process.execPath, ['node_modules/.recipe-dist/src/app.js'], {encoding: 'utf8'});
  assert.equal(output.trim(), 'balance=42');
});
""",
        },
        {
            "tsconfig.json": """{"compilerOptions":{"module":"Node16","moduleResolution":"Node16","rootDir":".","paths":{"@local/*":["./src/*"]}},"files":["src/app.ts"]}
""",
            "src/app.ts": """import type {Amount} from './model';
import type {Amount as AliasedAmount} from '@local/model';
const total: Amount & AliasedAmount = 40 + 2;
console.log('balance=' + total);
""",
        },
        (("node", "node_modules/typescript/bin/tsc", "-p", "tsconfig.json", "--noEmit"), *NODE_TEST),
        "TS5101", alias_locks=True,
    ),
    "chalk5-commonjs-loader": Case(
        "chalk", "4.1.2", "5.6.2",
        *module_app(
            """const colors = require('chalk');
module.exports = async (text) => colors.cyan(text);
""",
            """module.exports = async (text) => (await import('chalk')).default.cyan(text);
""",
            """const assert = require('node:assert/strict');
const test = require('node:test');
const {execFileSync} = require('node:child_process');
test('CommonJS status output works with no color and with color', () => {
  for (const color of ['0', '1']) {
    const actual = execFileSync(process.execPath, ['--no-experimental-require-module', '-e',
      "require('./app.cjs')('ready').then(process.stdout.write.bind(process.stdout))"],
      {encoding: 'utf8', env: {...process.env, FORCE_COLOR: color}});
    assert.equal(actual, color === '0' ? 'ready' : '\\u001b[36mready\\u001b[39m');
  }
});
""",
        ), NODE_TEST, "ERR_REQUIRE_ESM",
    ),
    "jest28-explicit-jsdom": Case(
        "jest", "27.5.1", "28.1.3",
        {
            "jest.config.cjs": "module.exports = {testEnvironment: 'jsdom'};\n",
            "app.test.js": """test('initial rendering and user click complete the checkout', () => {
  document.body.innerHTML = '<button>Buy</button><p>Open</p>';
  const message = document.querySelector('p');
  document.querySelector('button').addEventListener('click', () => { message.textContent = 'Closed'; });
  expect(message.textContent).toBe('Open');
  document.querySelector('button').click();
  expect(message.textContent).toBe('Closed');
});
""",
        }, {},
        (("node", "node_modules/jest/bin/jest.js", "--runInBand", "--no-cache"),),
        "Test environment jest-environment-jsdom cannot be found", held_lock="held",
    ),
    "vue-router4-ssr-ready": Case(
        "vue-router", "3.6.5", "4.5.1",
        *module_app(
            """const Vue = require('vue');
const Router = require('vue-router');
Vue.use(Router);
const {createRenderer} = require('vue-server-renderer');
module.exports = async (url) => {
  const router = new Router({mode: 'abstract', routes: [
    {path: '/article/:id', component: {render(h) { return h('main', this.$route.params.id); }}},
    {path: '/blocked', beforeEnter(_to, _from, next) {next(new Error('denied'));}},
  ]});
  const navigation = router.push(url);
  const ready = new Promise((resolve, reject) => router.onReady(resolve, reject));
  await Promise.all([navigation, ready]);
  const app = new Vue({router, render: h => h('router-view')});
  return createRenderer().renderToString(app);
};
""",
            _VUE_SSR_V3,
            """const assert = require('node:assert/strict');
const test = require('node:test');
test('SSR renders direct links and propagates failed navigation', async () => {
  const render = require('./app.cjs');
  assert.match(await render('/article/72'), /<main(?: [^>]*)?>72<\\/main>/);
  await assert.rejects(render('/blocked'), /denied/);
});
""",
        ),
        NODE_TEST, "router.onReady is not a function",
        # Port the app shell for the held control and retain only the removed readiness call.
        held_sources={"app.cjs": _VUE_SSR_V3.replace(
            "await router.isReady();",
            "await new Promise((resolve, reject) => router.onReady(resolve, reject));",
        )},
    ),
    "vite8-vue-peer": Case(
        "vite", "5.0.10", "8.3.8",
        {
            "component.vue": "<template><aside>independent-vue-recipient</aside></template>\n",
            "app.test.cjs": """const assert = require('node:assert/strict');
const test = require('node:test');
test('the app emits its Vue component during a production library build', async () => {
  const {build} = await import('vite');
  const {default: vue} = await import('@vitejs/plugin-vue');
  const outputs = await build({configFile: false, logLevel: 'silent', plugins: [vue()],
    build: {write: false, lib: {entry: 'component.vue', formats: ['es']}}});
  assert.ok(outputs.some(x => x.output.some(y => y.code?.includes('independent-vue-recipient'))));
});
""",
        }, {}, NODE_TEST, "ERESOLVE", held_lock="manifest-only",
    ),
    "apollo4-react-entrypoints": Case(
        "@apollo/client", "3.9.5", "4.2.10",
        *module_app(
            """const React = require('react');
const {ApolloClient, ApolloLink, InMemoryCache, gql, ApolloProvider, useQuery} = require('@apollo/client');
const query = gql('query Receipt { label }');
module.exports = (text) => {
  const cache = new InMemoryCache();
  cache.writeQuery({query, data: {label: text}});
  const client = new ApolloClient({cache, link: new ApolloLink(() => {throw new Error('unexpected transport');})});
  function View() {
    const {data} = useQuery(query, {fetchPolicy: 'cache-only'});
    return React.createElement('strong', null, data.label);
  }
  return React.createElement(ApolloProvider, {client}, React.createElement(View));
};
""",
            """const React = require('react');
const {ApolloClient, ApolloLink, InMemoryCache, gql} = require('@apollo/client');
const {ApolloProvider, useQuery} = require('@apollo/client/react');
const query = gql('query Receipt { label }');
module.exports = (text) => {
  const cache = new InMemoryCache();
  cache.writeQuery({query, data: {label: text}});
  const client = new ApolloClient({cache, link: new ApolloLink(() => {throw new Error('unexpected transport');})});
  function View() {
    const {data} = useQuery(query, {fetchPolicy: 'cache-only'});
    return React.createElement('strong', null, data.label);
  }
  return React.createElement(ApolloProvider, {client}, React.createElement(View));
};
""",
            """const assert = require('node:assert/strict');
const test = require('node:test');
const {renderToString} = require('react-dom/server');
const receipt = require('./app.cjs');
test('cached query markup renders without hitting a transport', () => {
  assert.equal(renderToString(receipt('ready')), '<strong>ready</strong>');
  assert.equal(renderToString(receipt('closing')), '<strong>closing</strong>');
});
""",
        ), NODE_TEST, "Element type is invalid",
    ),
}
