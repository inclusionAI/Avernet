import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import vm from 'node:vm';

const reactModule = await import('react');
const React = reactModule.default ?? reactModule;

const distPath = resolve('dist/index.umd.js');
const code = readFileSync(distPath, 'utf8');

const module = { exports: {} };
const context = {
  module,
  exports: module.exports,
  require(name) {
    if (name === 'react') {
      return React;
    }

    throw new Error(`Unexpected UMD dependency: ${name}`);
  },
  console,
};

try {
  vm.runInNewContext(code, context, {
    filename: 'dist/index.umd.js',
    timeout: 1000,
  });
} catch (error) {
  console.error('UMD contract failed: bundle cannot eval without Node globals.');
  console.error(error);
  process.exit(1);
}

if (typeof module.exports.StateMachineRunView !== 'function') {
  console.error('UMD contract failed: StateMachineRunView export is missing.');
  process.exit(1);
}

const require = createRequire(import.meta.url);
const packageExports = require('..');

if (typeof packageExports.StateMachineRunView !== 'function') {
  console.error('UMD contract failed: package main does not expose StateMachineRunView.');
  process.exit(1);
}

// The browser loader resolves both component names from the same global.
const browser = { React, console };
vm.runInNewContext(code, browser, { timeout: 1000 });
for (const name of [
  'StateMachineRunView',
  'UndercoverGamePanel',
  'CollaborationDefinitionCard',
  'CollaborationDefinitionPreview',
]) {
  for (const exports of [module.exports, packageExports, browser.bcsPanel]) {
    if (typeof exports?.[name] !== 'function') {
      throw new Error(`UMD contract failed: bcsPanel.${name} is missing.`);
    }
  }
}

const { build, loadConfigFromFile } = await import('vite');

// Compare every public name and type with the same sources built without
// literal sharing. Keep the reference in memory, outside dist and the host.
const { config } = await loadConfigFromFile({ command: 'build', mode: 'production' });
const [reference] = await build({
  ...config, configFile: false, plugins: [], logLevel: 'silent',
  build: { ...config.build, write: false },
});
const plain = { React, console };
vm.runInNewContext(reference.output[0].code, plain, { timeout: 1000 });
const amd = {};
const define = (deps, factory) => {
  if (deps.join() !== 'exports,react') throw new Error('Unexpected UMD dependencies');
  factory(amd, React);
};
define.amd = {};
vm.runInNewContext(code, { define, console }, { timeout: 1000 });
const signature = api => Object.keys(api).sort().map(k => k + ' ' + typeof api[k]).join('\n');
for (const api of [browser.bcsPanel, amd, module.exports, packageExports]) {
  if (signature(api) !== signature(plain.bcsPanel)) throw new Error('UMD export mismatch');
}
console.log('UMD parity passed for %d exports across global, AMD and CommonJS loaders.',
  Object.keys(amd).length);

// Compile a tiny styled component with the same Vite config. This catches
// accidental whitespace edits inside CSS strings and across interpolations.
const entry = resolve('src/quoted-style-check.ts');
const sample = 'ROUND: NOW, NEXT';
const repeated = 'display:flex;align-items:center;justify-content:center;'.repeat(8);
// Exercise both dot and optional access often enough to trigger key sharing.
const calls = Array(8).fill('obj?.readPanelEntry()').join(',');
const output = await build({
  logLevel: 'silent',
  plugins: [{
    name: 'test-quoted-content',
    resolveId(id) { if (resolve(id) === entry) return id.replaceAll('\\', '/'); },
    load(id) {
      if (resolve(id) === entry) return "import styled from 'styled-components';" +
        'export function read(obj) { return [obj?.readPanelEntry, ' + calls + ', obj && obj.readPanelEntry()]; }' +
        'export const proof = styled.div`' + repeated + '&::after{content:"' + sample + '";}color:${"blue"};`;';
    },
  }],
  build: {
    lib: { entry },
    write: false,
    rollupOptions: { external: ['react', 'styled-components'], output: { globals: { 'styled-components': 'styled' } } },
  },
});
const probe = { React, styled: { div: (strings, ...values) => String.raw({raw: strings}, ...values) } };
vm.runInNewContext(output[0].output[0].code, probe, { timeout: 1000 });
const counter = { n: 0, readPanelEntry() { return ++this.n; } };
const values = probe.bcsPanel.read(counter);
if (values[0] !== counter.readPanelEntry || values.slice(1).join() !== '1,2,3,4,5,6,7,8,9' ||
    probe.bcsPanel.read(undefined).some(value => value !== undefined) ||
    output[0].output[0].code.split('readPanelEntry').length !== 2) {
  throw new Error('The UMD must share a repeated key and preserve optional access, receiver and evaluation order');
}
const proof = probe.bcsPanel.proof;
if (!proof.includes('"' + sample + '"') || !proof.includes(repeated) || !proof.includes('color:blue')) {
  throw new Error('The UMD build changed a CSS literal or an interpolation');
}
console.log('UMD contract passed: all bcsPanel components are available and styled content is preserved.');
