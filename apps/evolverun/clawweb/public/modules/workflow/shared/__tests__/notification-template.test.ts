// @vitest-environment node
import { readFileSync } from 'node:fs';
import { Worker } from 'node:worker_threads';
import ts from 'typescript';
import { describe, expect, it } from 'vitest';
import { isNotificationRecipientTemplate as accepts } from '../notification-template.js';

const valid = [
  '{{a}}', '{{.}}', '{{..}}', '{{a.}}', '{{a..b}}', '{{A_Z-9.@}}',
  '{{a[0]}}', '{{a[01][123].b[9]..}}', '{{a[0]..}}', '{{a[0]..[1]}}',
  '\n\t{{a[0].-}}\r\n', '{{a | default: b[1]..}}', '{{a|default: .}}',
  '{{a|default: true}}', '{{a|default: false}}', '{{a|default: 0xFF}}',
  '{{a|default: 0b10}}', '{{a|default: 0o7}}', '{{a|default: +Infinity}}',
  '{{a|default: -1.2e+3}}', '{{a|default: ""}}', "{{a|default: '}}", '{{a|default: "}}',
  '{{a|default: "not an expression | { [ ]"}}', '{{a|default: b \t}}',
  '\ufeff{{a\u2028|\u2000default:\u00a0b\u3000}}\u2029',
];
const invalid = [
  '', '{{}}', '{{ a}}', '{{a }}', '{{a\t}}', '{{a[0].}}', '{{a[0].[1]}}',
  '{{a[]}}', '{{a[-1]}}', '{{a[1.0]}}', '{{a[１]}}', '{{a[0]b}}', '{{é}}',
  '{{a/b}}', '{{a:b}}', '{{a()}}', '{{a+b}}', 'prefix {{a}}', '{{a}} suffix',
  '{{a}}{{b}}', '{{{{-.-}}', '{{a|default:}}', '{{a|default:\t }}',
  '{{a|Default: b}}', '{{a|default : b}}', '{{a|default: []}}', '{{a|default: NaN!}}',
  '{{a|default: b[0].}}', '{{a|default: b|default: c}}', '{{a|default: "x}x"}}',
  '{{a|default: {}}}', '\u0085{{a}}', '{{a}}\u180e',
];

describe('notification whole-template exact authoring grammar', () => {
  it.each(valid)('accepts without rewriting %j', value => { expect(accepts(value)).toBe(true); });
  it.each(invalid)('rejects %j', value => { expect(accepts(value)).toBe(false); });
  it('uses precisely ECMAScript whitespace, not Unicode whitespace approximations', () => {
    const spaces = [9, 10, 11, 12, 13, 32, 160, 0x1680, ...Array.from({ length: 11 }, (_, i) => 0x2000 + i),
      0x2028, 0x2029, 0x202f, 0x205f, 0x3000, 0xfeff];
    for (const code of spaces) {
      const space = String.fromCharCode(code);
      expect(accepts(`${space}{{a${space}|${space}default:${space}b${space}}}${space}`)).toBe(true);
      expect(accepts(`{{${space}a}}`)).toBe(false);
      expect(accepts(`{{a${space}}}`)).toBe(false);
    }
  });
  it('terminates on geometrically growing pathological and valid input with a coarse worker deadline', async () => {
    // Compile the actual dependency-free parser; an isolated worker can be killed
    // if a future regression blocks synchronously. No fragile timing-ratio claim.
    const source = readFileSync(new URL('../notification-template.ts', import.meta.url), 'utf8');
    const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
    const worker = new Worker(`const exports = {};\n${compiled}\n
      const { parentPort } = require('node:worker_threads');
      const results = [];
      for (const n of [1024, 16384, 262144, 1048576]) {
        const cases = [
          ['{{{{-' + '.-'.repeat(n), false],
          ['{{{{-.' + '-.'.repeat(n), false],
          ['{{{{-|default:' + '\\t'.repeat(n), false],
          ['{{' + '.-'.repeat(n) + '[0][123]..}}', true],
          ['{{a|default:' + '\\t'.repeat(n) + '}}', false],
          ['{{a|default:' + '.-'.repeat(n) + '[0][123]..}}', true],
          ['{{a|default:' + '.-'.repeat(n) + '[0].}}', false],
          ['{{a|default:"' + 'x'.repeat(n) + '}"}}', false],
        ];
        for (const [value, expected] of cases) results.push(exports.isNotificationRecipientTemplate(value) === expected);
      }
      parentPort.postMessage(results);
    `, { eval: true });
    try {
      const results = await new Promise<boolean[]>((resolve, reject) => {
        const timer = setTimeout(() => { void worker.terminate(); reject(new Error('Parser exceeded 10 second worker deadline')); }, 10_000);
        worker.once('message', results => { clearTimeout(timer); resolve(results); });
        worker.once('error', error => { clearTimeout(timer); reject(error); });
      });
      expect(results).toHaveLength(32);
      expect(results.every(Boolean)).toBe(true);
    } finally { await worker.terminate(); }
  }, 15_000);
});
