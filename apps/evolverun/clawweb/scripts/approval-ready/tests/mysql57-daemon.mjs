import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { isAbsolute, join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { testEnv } from './helpers.mjs';

// This harness accepts a binary installation, never an existing socket, schema,
// URL or deployment config. Socket-only from first startup to shutdown.
export async function startMysql57(t) {
  const base = process.env.MYSQL57_BASEDIR;
  assert.ok(base && isAbsolute(base), 'Set MYSQL57_BASEDIR to a local MySQL 5.7 binary installation');
  const mysqld = join(base, 'bin/mysqld'), mysql = join(base, 'bin/mysql');
  const version = execFileSync(mysqld, ['--no-defaults', '--version'], { env: testEnv, encoding: 'utf8' });
  assert.match(version, /\b5\.7\.\d+\b/);
  const root = mkdtempSync(join(tmpdir(), 'ar57-'));
  const socket = join(root, 's');
  assert.ok(Buffer.byteLength(socket) < 104, 'Set TMPDIR to a shorter path for Unix sockets');
  const env = { ...testEnv, HOME: root, MYSQL_TEST_LOGIN_FILE: join(root, 'no-login-file') };
  let daemon, exited;
  t.after(async () => {
    if (daemon && daemon.exitCode == null && daemon.signalCode == null) daemon.kill('SIGTERM');
    if (exited) await exited;
    rmSync(root, { recursive: true, force: true });
  });
  const common = ['--no-defaults', `--basedir=${base}`, `--datadir=${root}/data`,
    '--skip-networking', `--socket=${socket}`, `--pid-file=${root}/pid`, `--log-error=${root}/error.log`,
    '--innodb-buffer-pool-size=32M', '--secure-file-priv=NULL'];
  if (existsSync(join(base, 'share/mysql/english/errmsg.sys'))) common.push(`--lc-messages-dir=${base}/share/mysql`);
  execFileSync(mysqld, [...common, '--initialize-insecure'], { env, timeout: 60000 });
  daemon = spawn(mysqld, common, { env, stdio: 'ignore' });
  exited = once(daemon, 'exit');
  const clientArgs = ['--no-defaults', '--protocol=SOCKET', `--socket=${socket}`, '--batch'];
  const client = (sql, database, user = 'root') => execFileSync(mysql, [...clientArgs, `--user=${user}`, ...(database ? [database] : [])], {
    env, input: sql, timeout: 10000, stdio: ['pipe', 'pipe', 'pipe'], encoding: 'utf8',
  });
  for (let attempt = 0; attempt < 150; attempt++) {
    if (daemon.exitCode !== null || daemon.signalCode !== null) throw new Error('Disposable mysqld failed to start');
    if (existsSync(socket)) {
      try { client('SELECT 1'); return { dba: client, socket, version: version.trim() }; } catch { /* not yet accepting connections */ }
    }
    await sleep(100);
  }
  throw new Error('Disposable mysqld did not become ready');
}
