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

// Compile a tiny styled component with the same Vite config. This catches
// accidental whitespace edits inside CSS strings and across interpolations.
const { build } = await import('vite');
const entry = resolve('src/quoted-style-check.ts');
const sample = 'ROUND: NOW, NEXT';
const repeated = 'display:flex;align-items:center;justify-content:center;'.repeat(8);
const output = await build({
  logLevel: 'silent',
  plugins: [{
    name: 'test-quoted-content',
    resolveId(id) { if (resolve(id) === entry) return id.replaceAll('\\', '/'); },
    load(id) {
      if (resolve(id) === entry) return "import styled from 'styled-components';" +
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
const proof = probe.bcsPanel.proof;
if (!proof.includes('"' + sample + '"') || !proof.includes(repeated) || !proof.includes('color:blue')) {
  throw new Error('The UMD build changed a CSS literal or an interpolation');
}
console.log('UMD contract passed: all bcsPanel components are available and styled content is preserved.');
