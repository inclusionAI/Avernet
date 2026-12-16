import { readFileSync } from 'node:fs';
import { isIP } from 'node:net';
import { isAbsolute } from 'node:path';

// Only fixed messages from this composition root may reach stderr. Drivers, TLS,
// filesystem errors and argument parsers sometimes include secrets or paths.
export class OperatorError extends Error {}

function required(value, message) {
  if (!value) throw new OperatorError(message);
  return value;
}

export function mysqlOptions(env) {
  const user = required(env.ZDAS_USER, 'Set ZDAS_USER.');
  const database = required(env.ZDAS_DATABASE, 'Set ZDAS_DATABASE.');
  const { ZDAS_PASSWORD: password } = env;
  const options = { user, database, password, connectionLimit: 1,
    multipleStatements: false, connectTimeout: 10000, supportBigNumbers: true };
  if (env.ZDAS_SOCKET) {
    if (!isAbsolute(env.ZDAS_SOCKET) || env.ZDAS_HOST || env.ZDAS_PORT) {
      throw new OperatorError('Use an absolute ZDAS_SOCKET or a TCP target, not both.');
    }
    return { ...options, socketPath: env.ZDAS_SOCKET };
  }
  const host = required(env.ZDAS_HOST, 'Set ZDAS_SOCKET or a certificate-matching ZDAS_HOST.');
  // mysql2 performs its explicit SAN check against a DNS servername. Do not
  // downgrade to unauthenticated TCP for IP literals, including loopback.
  if (isIP(host) || !/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/i.test(host)) {
    throw new OperatorError('Use a DNS hostname for verified TLS, or a local socket.');
  }
  if (!/^\d{1,5}$/.test(env.ZDAS_PORT ?? '') || +env.ZDAS_PORT < 1 || +env.ZDAS_PORT > 65535) {
    throw new OperatorError('Explicit ZDAS_PORT must be 1–65535.');
  }
  return { ...options, host, port: Number(env.ZDAS_PORT), ssl: {
    minVersion: 'TLSv1.2', rejectUnauthorized: true, verifyIdentity: true,
    ...(env.ZDAS_TLS_CA_FILE && { ca: readFileSync(env.ZDAS_TLS_CA_FILE) }),
  } };
}

export async function openDatabase(env, readonly) {
  if (env.DATABASE_MODE === 'sqlite') {
    if (!env.SQLITE_PATH || !isAbsolute(env.SQLITE_PATH)) throw new OperatorError('Set an absolute SQLITE_PATH for an existing local database.');
    const { default: Database } = await import('better-sqlite3');
    const { SqliteDatabase } = await import('../../public/shared/dist/server/db/sqlite-database.js');
    return new SqliteDatabase(new Database(env.SQLITE_PATH, { readonly, fileMustExist: true, timeout: 5000 }));
  }
  if (['mysql', 'zdas'].includes(env.DATABASE_MODE)) {
    const { default: mysql } = await import('mysql2/promise');
    const { MysqlDatabase } = await import('../../public/shared/dist/server/db/mysql-database.js');
    return new MysqlDatabase(mysql.createPool(mysqlOptions(env)), env.DATABASE_MODE);
  }
  throw new OperatorError('Explicit DATABASE_MODE=sqlite, mysql or zdas is required.');
}
