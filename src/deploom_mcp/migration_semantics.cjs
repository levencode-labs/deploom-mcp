"use strict";

const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {readFileSync} = require("node:fs");
const vm = require("node:vm");

function alpha(css) {
    const color = /#[\da-f]{6}\b|#[\da-f]{3}\b|rgba?\([^)]*\)/i.exec(css);
    assert.ok(color);
    if (color[0].slice(0, 5).toLowerCase() !== "rgba(") return 1;
    const value = Number(color[0].slice(0, -1).split(",").at(-1));
    assert.ok(Number.isFinite(value) && value >= 0 && value <= 1);
    return value;
}

async function main() {
    assert.equal(process.versions.node.split(".")[0], "24");
    const [, , path, sha256] = process.argv;
    const bundle = readFileSync(path);
    assert.equal(createHash("sha256").update(bundle).digest("hex"), sha256);

    // The pinned browser bundle receives neither Node APIs nor a browser capable of loading files.
    const context = vm.createContext(Object.create(null), {codeGeneration: {strings: false, wasm: false}});
    vm.runInContext(
        'globalThis.window = {less: {onReady: false}, document: {currentScript: {}}, location: {}};',
        context,
    );
    vm.runInContext(bundle.toString("utf8"), context, {timeout: 2000});
    const less = vm.runInContext("window.less", context);
    assert.equal(less.version.join("."), "4.9.1");

    const cases = [];
    for await (const chunk of process.stdin) cases.push(chunk);
    const results = [];
    for (const {kind, before, after} of JSON.parse(Buffer.concat(cases).toString("utf8"))) {
        try {
            const options = {javascriptEnabled: false, plugins: []};
            const a = await less.render(before, options);
            const b = await less.render(after, options);
            assert.equal(a.imports.length + b.imports.length, 0);
            const row = {equal: a.css === b.css};
            if (kind === "color") Object.assign(row, {beforeAlpha: alpha(a.css), afterAlpha: alpha(b.css)});
            results.push(row);
        } catch {
            results.push(null);
        }
    }
    process.stdout.write(JSON.stringify(results));
}

main().catch(() => { process.exitCode = 1; });
