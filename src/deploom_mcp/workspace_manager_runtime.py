"""Trusted Node preload and physical graph observation for the native profiles."""

OFFLINE_PRELOAD = r'''
'use strict';

const fs = require('node:fs');
const dns = require('node:dns');
const net = require('node:net');
const dgram = require('node:dgram');
const {syncBuiltinESMExports} = require('node:module');
const status = process.env.DEPLOOM_NATIVE_MANAGER_NETWORK_STATUS;
const marker = process.env.DEPLOOM_NATIVE_NETWORK_MARKER;
if (!status && !marker) throw new Error('Missing native network observation channel');
delete process.env.DEPLOOM_NATIVE_NETWORK_MARKER;
const writeOutput = fs.writeSync.bind(fs, 1);
const appendStatus = fs.appendFileSync.bind(fs, status);
function record(event) {
    if (status) appendStatus(event + '\n');
    else writeOutput('\n' + marker + ':' + event + '\n');
}
record('ready');

function deny() {
    record('denied');
    throw Object.assign(new Error('Network denied by native cache-only profile'),
                        {code: 'DEPLOOM_NATIVE_NETWORK_DENIED'});
}

net.Socket.prototype.connect = deny;
dgram.Socket.prototype.connect = dgram.Socket.prototype.send = deny;
for (const namespace of [dns, dns.promises, dns.Resolver.prototype, dns.promises.Resolver.prototype]) {
    for (const key of Object.getOwnPropertyNames(namespace)) {
        if (/^(lookup|resolve|reverse)/.test(key) && typeof namespace[key] === 'function')
            namespace[key] = deny;
    }
}
syncBuiltinESMExports();
'''

GRAPH_PROBE = r'''
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {createRequire} = require('node:module');
const [mode, cache, serializedOwners] = process.argv.slice(2);
const root = process.cwd();
const owners = JSON.parse(serializedOwners);
const yarn = mode === 'yarn';
const api = yarn ? require(path.join(root, '.pnp.cjs')) : null;
if (yarn && (!process.versions.pnp || !api.findPackageLocator(root + path.sep)))
    throw new Error('P04_PNP_LOADER_UNPROVEN');

function inside(base, file) {
    const relative = path.relative(base, file);
    if (relative === '..' || relative.startsWith('..' + path.sep) || path.isAbsolute(relative))
        return null;
    return relative.split(path.sep).join('/');
}

const workspaces = new Map(owners.map(owner => [path.normalize(path.join(root, owner)), owner]));
const nodes = Object.create(null);
const visiting = new Set();

function describe(file) {
    const location = path.dirname(file);
    const owner = workspaces.get(location);
    if (owner !== undefined) return 'workspace:' + owner;
    if (!yarn) {
        const record = inside(path.join(root, 'node_modules', '.pnpm'), location);
        if (!record) throw new Error('P04_VIRTUAL_STORE_UNPROVEN');
        return 'store:' + record;
    }
    const locator = api.findPackageLocator(location + path.sep);
    if (!locator || locator.reference.startsWith('workspace:'))
        throw new Error('P04_PNP_LOCATOR_UNPROVEN');
    const physical = api.resolveVirtual(location) || location;
    const zipLocation = inside(cache, physical);
    if (!zipLocation || !zipLocation.includes('.zip/'))
        throw new Error('P04_PNP_CACHE_LOCATION_UNPROVEN');
    return 'pnp:' + JSON.stringify([locator.name, locator.reference, zipLocation]);
}

function resolve(file, name) {
    if (yarn) {
        const issuer = api.findPackageLocator(file);
        const info = issuer && api.getPackageInformation(issuer);
        if (!info || info.packageDependencies.get(name) == null) return null;
        const target = api.resolveToUnqualified(name, file, {considerBuiltins: false});
        return target && path.normalize(path.join(target, 'package.json'));
    }
    for (const location of createRequire(file).resolve.paths(name) || []) {
        const installed = path.join(location, name);
        if (inside(root, installed) !== null && fs.lstatSync(installed, {throwIfNoEntry: false})) {
            // Inspect the installed package even when its export map hides its manifest.
            return fs.realpathSync(path.join(installed, 'package.json'));
        }
    }
    return null;
}

function visit(file) {
    const key = describe(file);
    if (visiting.has(key)) return key;
    if (visiting.size >= 512) throw new Error('P04_PHYSICAL_GRAPH_LIMIT');
    visiting.add(key);
    const raw = fs.readFileSync(file);
    if (raw.length > 1024 * 1024) throw new Error('P04_PHYSICAL_MANIFEST_LIMIT');
    const manifest = JSON.parse(raw);
    const edges = [];
    const sections = ['dependencies', 'optionalDependencies', 'peerDependencies'];
    if (key.startsWith('workspace:')) sections.push('devDependencies');
    for (const section of sections) {
        for (const [name, spec] of Object.entries(manifest[section] || {})) {
            const destination = resolve(file, name);
            edges.push([section, name, spec, destination ? visit(destination) : null,
                section === 'peerDependencies' && manifest.peerDependenciesMeta?.[name]?.optional === true]);
        }
    }
    edges.sort((a,b) => JSON.stringify(a).localeCompare(JSON.stringify(b), 'en'));
    nodes[key] = {name: manifest.name, version: manifest.version,
        manifestSha256: createHash('sha256').update(raw).digest('hex'), edges};
    return key;
}

for (const owner of owners) visit(path.join(root, owner, 'package.json'));
console.log(JSON.stringify({loader: yarn ? 'YARN_PNP_CJS' : 'PNPM_ISOLATED_VIRTUAL_STORE', nodes}));
'''
