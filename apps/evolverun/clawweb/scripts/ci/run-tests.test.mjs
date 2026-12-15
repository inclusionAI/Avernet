import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, realpathSync, renameSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { main, selectWorkspacePackages, testTimeoutMs, testWorkerCount } from './run-tests.mjs';
import { classifyResult, writeReports } from './test-reports.mjs';
import { verifyPackageBoundaries } from './verify-package-boundaries.mjs';

function verifyFixture(root) {
  return verifyPackageBoundaries(['workflow', 'shared'].map(name => ({ root: join(root, 'public', name) })));
}

const json = { numTotalTests: 1, numPassedTests: 1, numFailedTests: 0,
  numPendingTests: 0, numFailedTestSuites: 0, success: true, testResults: [{ status: 'passed' }] };
test('uses available CPUs up to four coverage workers without oversubscribing small runners', () => {
  assert.equal(testWorkerCount(1), 1);
  assert.equal(testWorkerCount(2), 2);
  assert.equal(testWorkerCount(4), 4);
  assert.equal(testWorkerCount(16), 4);
});

test('reserves bounded report and coverage time for Workflow only', () => {
  assert.equal(testTimeoutMs('@avernet/workflow'), 900_000);
  assert.equal(testTimeoutMs('@avernet/clawinsight'), 600_000);
  assert.equal(testTimeoutMs('@ocb/clawweb'), 600_000);
});

test('nonzero exit cannot be overridden by a passing JSON report', () => {
  assert.equal(classifyResult(json, { status: 1 }).status, 'FAIL');
});
test('failed JSON cannot be overridden by exit zero', () => {
  assert.equal(classifyResult({ ...json, success: false, numFailedTests: 1 }, { status: 0 }).status, 'FAIL');
});
test('zero tests with suite error is failure, not NO_TESTS', () => {
  assert.equal(classifyResult({ ...json, numTotalTests: 0, numPassedTests: 0,
    numFailedTestSuites: 1 }, { status: 0 }).status, 'FAIL');
});
test('empty successful collection is explicitly NO_TESTS', () => {
  assert.equal(classifyResult({ ...json, numTotalTests: 0, numPassedTests: 0,
    testResults: [] }, { status: 0 }).status, 'NO_TESTS');
});
test('invalid counters are an error', () => {
  assert.throws(() => classifyResult({ ...json, numPassedTests: undefined }, { status: 0 }));
});
test('earlier failure survives later success; escaped XML remains readable', () => {
  const root = mkdtempSync(join(tmpdir(), 'clawweb-report-'));
  try {
    const rows = ['FAIL', 'PASS'].map((status, index) => {
      const reportDir = join(root, String(index)); mkdirSync(reportDir);
      writeFileSync(join(reportDir, 'junit.xml'), '<testsuites><testsuite name="sample"><testcase name="a &amp; b"/></testsuite></testsuites>');
      return { name: `pkg-${index}`, path: `pkg-${index}`, root, reportDir,
        status, total: 1, passed: index, failed: 1-index };
    });
    assert.equal(writeReports(root, root, rows, { node: process.version }), 1);
    assert.equal(JSON.parse(readFileSync(join(root, 'summary.json'))).totals.failed, 1);
    assert.match(readFileSync(join(root, 'junit.xml'), 'utf8'), /a &amp; b/);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('merges entity-heavy JUnit logs verbatim without exhausting the parser budget', () => {
  const root = mkdtempSync(join(tmpdir(), 'clawweb-report-logs-'));
  try {
    const reportDir = join(root, 'package'); mkdirSync(reportDir);
    const log = '&quot;'.repeat(1_000_001);
    writeFileSync(join(reportDir, 'junit.xml'), `<testsuites><testsuite name="logs"><testcase name="a &amp; b"/>
      <system-out>${log}</system-out><system-err>&lt;error&gt;</system-err></testsuite></testsuites>`);
    const row = { name: 'workflow', path: 'workflow', root, reportDir, status: 'PASS', total: 1, passed: 1, failed: 0 };
    assert.equal(writeReports(root, root, [row], { node: process.version }), 0);
    const merged = readFileSync(join(root, 'junit.xml'), 'utf8');
    assert.ok(merged.includes(log));
    assert.match(merged, /name="a &amp; b"/);
    assert.match(merged, /<system-err>&lt;error&gt;<\/system-err>/);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('still rejects JUnit entity declarations when console logs are opaque', () => {
  const root = mkdtempSync(join(tmpdir(), 'clawweb-report-dtd-'));
  try {
    const reportDir = join(root, 'package'); mkdirSync(reportDir);
    writeFileSync(join(reportDir, 'junit.xml'), '<!DOCTYPE testsuites [<!ENTITY x "unsafe">]><testsuites/>');
    const row = { name: 'workflow', path: 'workflow', root, reportDir, status: 'PASS', total: 1, passed: 1, failed: 0 };
    assert.equal(writeReports(root, root, [row], { node: process.version }), 1);
    assert.equal(row.status, 'ERROR');
    assert.match(row.error, /DTD is not allowed/);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('keeps a subprocess timeout visible when its JUnit report was truncated', () => {
  const root = mkdtempSync(join(tmpdir(), 'clawweb-report-timeout-'));
  try {
    const reportDir = join(root, 'package'); mkdirSync(reportDir);
    writeFileSync(join(reportDir, 'junit.xml'), '<testsuites><testsuite name="partial"><system-out>logs');
    const row = { name: '@avernet/workflow', path: 'workflow', root, reportDir,
      status: 'FAIL', total: 1, passed: 1, failed: 0, exitCode: null, signal: 'SIGKILL',
      error: 'spawnSync node ETIMEDOUT' };
    assert.equal(writeReports(root, root, [row], { node: process.version }), 1);
    const summary = JSON.parse(readFileSync(join(root, 'summary.json'), 'utf8'));
    assert.equal(summary.packages[0].error, 'spawnSync node ETIMEDOUT');
    assert.equal(summary.status, 'FAIL');
    assert.equal(summary.coverageComplete, false);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('collection errors are tracked separately from assertion failures', () => {
  const result = classifyResult({ ...json, testResults: [{ status: 'failed', assertionResults: [] }] }, { status: 1 });
  assert.equal(result.collectionErrors, 1);
});
test('signals and timeouts cannot produce success', () => {
  assert.equal(classifyResult(json, { status: null, signal: 'SIGKILL' }).status, 'FAIL');
  assert.equal(classifyResult(json, { status: 0, error: new Error('timeout') }).status, 'FAIL');
});
test('keeps passing console output in JUnit and failing output visible without weakening failures', () => {
  const root = mkdtempSync(join(tmpdir(), 'clawweb-console-'));
  try {
    const pkg = join(root, 'public/sample');
    mkdirSync(join(pkg, 'src'), { recursive: true });
    writeFileSync(join(root, 'package.json'), JSON.stringify({ workspaces: ['public/sample'] }));
    writeFileSync(join(pkg, 'package.json'), JSON.stringify({
      name: 'console-fixture', type: 'module', scripts: { test: 'vitest run' },
    }));
    symlinkSync(fileURLToPath(new URL('../../node_modules', import.meta.url)), join(pkg, 'node_modules'), 'dir');
    writeFileSync(join(pkg, 'src/sample.js'), 'export const value = 1;');
    writeFileSync(join(pkg, 'src/passes.test.js'), `
      import { expect, it } from 'vitest';
      import { value } from './sample.js';
      it('passes', () => { console.log('passing-console-marker'); expect(value).toBe(1); });
    `);
    writeFileSync(join(pkg, 'src/fails.test.js'), `
      import { expect, it } from 'vitest';
      import { value } from './sample.js';
      it('fails', () => { console.error('failing-console-marker'); expect(value).toBe(2); });
    `);
    const child = spawnSync(process.execPath, [fileURLToPath(new URL('./run-tests.mjs', import.meta.url)), 'test', root], {
      encoding: 'utf8', timeout: 30_000, env: { ...process.env, CI: 'true' },
    });
    assert.ifError(child.error);
    assert.equal(child.status, 1);
    const output = child.stdout + child.stderr;
    assert.doesNotMatch(output, /passing-console-marker/);
    assert.match(output, /failing-console-marker/);
    const report = JSON.parse(readFileSync(join(root, 'test-results/summary.json'), 'utf8'));
    assert.equal(report.totals.total, 2);
    assert.equal(report.totals.failed, 1);
    const junit = readFileSync(join(root, 'test-results/junit.xml'), 'utf8');
    assert.match(junit, /passing-console-marker/);
    assert.match(junit, /failing-console-marker/);
  } finally { rmSync(root, { recursive: true, force: true }); }
});
test('package scope selects only OCB-owned internal packages', () => {
  const packages = [
    { name: '@avernet/example', path: '.build/avernet/apps/evolverun/clawweb/public/modules/example' },
    { name: '@ocb/example', path: 'internal/modules/example' },
    { name: '@ocb/host', path: 'internal/bootstrap/clawweb' },
  ];
  assert.deepEqual(selectWorkspacePackages(packages, 'internal').map(pkg => pkg.name),
    ['@ocb/example', '@ocb/host']);
  assert.deepEqual(selectWorkspacePackages(packages, 'public').map(pkg => pkg.name),
    ['@avernet/example']);
});

function fixture(t, source) {
  const root = mkdtempSync(join(tmpdir(), 'clawweb-boundaries-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  for (const name of ['workflow', 'shared']) {
    mkdirSync(join(root, 'public', name), { recursive: true });
    writeFileSync(join(root, 'public', name, 'package.json'), JSON.stringify({ name: `@avernet/${name}` }));
  }
  const directory = join(root, 'public/workflow/web/__tests__');
  mkdirSync(directory, { recursive: true });
  writeFileSync(join(directory, 'sample.test.tsx'), source);
  return root;
}

for (const source of [
  "import { x } from '../../../shared/client'",
  "export { x } from '../../../shared/client'",
  "const x = import('../../../shared/client')",
  "vi.mock('@avernet/shared/client', () => import('../../../shared/client'))",
  "vi.mock('../../../shared/client', () => ({}))",
  "vi.importActual('../../../shared/client')",
  "require('../../../shared/client')",
]) {
  test(`rejects cross-package references in tests: ${source}`, (t) => {
    assert.throws(() => verifyFixture(fixture(t, source)), /relative import escapes package/);
  });
}

test('accepts public package entry points and package-local relative imports', (t) => {
  const root = fixture(t, "import { x } from '@avernet/clawweb-shared/web/api/client'; import { y } from '../hooks'; vi.mock('../local')");
  assert.equal(verifyFixture(root), 2);
});

test('rejects public imports of internal packages', (t) => {
  assert.throws(() => verifyFixture(fixture(t, "import x from '@ocb/private'")), /imports OCB/);
});

test('resolves symlinked directories even when the imported file has not been generated', (t) => {
  const root = fixture(t, "import x from './linked/not-generated'");
  symlinkSync(join(root, 'public/shared'), join(root, 'public/workflow/web/__tests__/linked'), 'dir');
  assert.throws(() => verifyFixture(root), /relative import escapes package/);
});

test('does not check generated output or installed dependencies', (t) => {
  const root = fixture(t, "import x from '../hooks'");
  for (const name of ['dist', 'dist-server', 'node_modules']) {
    const directory = join(root, 'public/workflow', name);
    mkdirSync(directory);
    writeFileSync(join(directory, 'generated.js'), "import x from '../../shared/client'");
  }
  assert.equal(verifyFixture(root), 2);
});

test('fails closed when no packages are discovered', () => {
  assert.throws(() => verifyPackageBoundaries([]), /No public ClawWeb packages/);
});


test('existing ci:check entry rejects a boundary violation before invoking package checks', (t) => {
  const root = fixture(t, "import x from '../../../shared/client'");
  writeFileSync(join(root, 'package.json'), JSON.stringify({ workspaces: ['public/workflow', 'public/shared'] }));
  assert.throws(() => main(['check', root]), /relative import escapes package/);
});

test('parallel package groups merge to the same complete gate', (t) => {
  // All GitHub jobs use the same checkout path. Coverage uses real source paths.
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'clawweb-ci-groups-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const names = ['@avernet/workflow', '@avernet/other'];
  const workspaces = ['public/workflow', 'public/other'];
  writeFileSync(join(root, 'package.json'), JSON.stringify({ workspaces }));
  for (const [index, name] of names.entries()) {
    const pkg = join(root, workspaces[index]);
    mkdirSync(join(pkg, 'src'), { recursive: true });
    writeFileSync(join(pkg, 'package.json'), JSON.stringify({ name, type: 'module', scripts: { test: 'vitest run' } }));
    symlinkSync(fileURLToPath(new URL('../../node_modules', import.meta.url)), join(pkg, 'node_modules'), 'dir');
    const count = index === 0 ? 4 : 1;
    writeFileSync(join(pkg, 'src/branch.js'), 'export const branch = on => on ? 1 : 0;');
    for (let i = 0; i < count; i += 1) {
      writeFileSync(join(pkg, `src/value-${i}.js`), `export const value = ${i};`);
      writeFileSync(join(pkg, `src/value-${i}.test.js`), `
        import { expect, it } from 'vitest';
        import { value } from './value-${i}.js';
        import { branch } from './branch.js';
        it('${index}-${i}', () => {
          expect(value).toBe(${i});
          expect(branch(${i % 2 === 0})).toBe(${i % 2 === 0 ? 1 : 0});
        });
      `);
    }
    writeFileSync(join(pkg, 'src/untouched.js'), 'export const untouched = 0;');
  }
  const out = join(root, 'test-results');
  const summary = () => JSON.parse(readFileSync(join(out, 'summary.json'), 'utf8'));
  const run = (expected, ...args) => {
    const child = spawnSync(process.execPath, [fileURLToPath(new URL('./run-tests.mjs', import.meta.url)), 'test', root, ...args], {
      encoding: 'utf8', timeout: 30_000, env: { ...process.env, CI: 'true' },
    });
    assert.ifError(child.error);
    assert.equal(child.status, expected, child.stdout + child.stderr);
    return child;
  };
  const input = join(root, 'ci-input');
  const artifact = group => join(input, `clawweb-test-input-${group}`);
  const save = (group, expected = 0) => {
    run(expected, '--ci-group', group);
    rmSync(artifact(group), { recursive: true, force: true });
    renameSync(out, artifact(group));
  };

  run(0);
  const baseline = summary();
  assert.equal(baseline.totals.passed, 5);
  mkdirSync(input);
  save('remaining');
  assert.deepEqual(JSON.parse(readFileSync(join(artifact('remaining'), 'summary.json'))).packages.map(pkg => pkg.name), [names[1]]);
  assert.match(run(1, '--ci-group', 'collect').stdout, /clawweb-test-input-workflow/);
  save('workflow');
  assert.deepEqual(JSON.parse(readFileSync(join(artifact('workflow'), 'summary.json'))).packages.map(pkg => pkg.name), [names[0]]);
  run(0, '--ci-group', 'collect');
  const merged = summary();
  assert.equal(merged.coverageComplete, true);
  assert.deepEqual(merged.totals, baseline.totals);
  assert.deepEqual(merged.coverage, baseline.coverage);
  const junit = readFileSync(join(out, 'junit.xml'), 'utf8');
  for (const name of ['0-0', '0-1', '0-2', '0-3', '1-0']) {
    assert.equal(junit.split(`name="${name}"`).length, 2);
  }

  const workflowJunit = join(artifact('workflow'), 'packages', '1--avernet-workflow', 'junit.xml');
  const originalJunit = readFileSync(workflowJunit);
  writeFileSync(workflowJunit, '');
  assert.match(run(1, '--ci-group', 'collect').stdout, /Missing suites in JUnit report/);
  writeFileSync(workflowJunit, originalJunit);

  writeFileSync(join(root, workspaces[0], 'src/value-0.js'), 'export const value = -1;');
  save('workflow', 1);
  run(1, '--ci-group', 'collect');
  assert.equal(summary().totals.failed, 1);
  rmSync(artifact('remaining'), { recursive: true });
  assert.match(run(1, '--ci-group', 'collect').stdout, /clawweb-test-input-remaining/);
});
