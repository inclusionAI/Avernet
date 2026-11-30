import { expect, it, vi } from 'vitest';
import { MysqlDatabase } from '../mysql-database.js';

it('reuses one connection for nested writes without changing session transaction policy', async () => {
  const order: string[] = [];
  const conn = { query: vi.fn(async (sql: string) => { order.push(sql); return [[{ value: 1 }], []]; }),
    beginTransaction: vi.fn(async () => { order.push('begin'); }), commit: vi.fn(async () => { order.push('commit'); }),
    rollback: vi.fn(), release: vi.fn() };
  const pool = { getConnection: vi.fn(async () => conn) };
  const db = new MysqlDatabase(pool as any);
  await db.transaction(async tx => { await tx.query('first read'); await tx.transaction(async nested => { expect(nested).toBe(tx); await nested.query('nested read'); }); });
  expect(order).toEqual(['begin', 'first read', 'nested read', 'commit']);
  expect(pool.getConnection).toHaveBeenCalledOnce(); expect(conn.release).toHaveBeenCalledOnce();
  order.length = 0;
  await db.transaction(async tx => { await tx.query('ordinary transaction'); });
  expect(order).toEqual(['begin', 'ordinary transaction', 'commit']);
});

it('rolls back and releases the connection on a failed admission transaction', async () => {
  const conn = { query: vi.fn(), beginTransaction: vi.fn(), commit: vi.fn(), rollback: vi.fn(), release: vi.fn() };
  const db = new MysqlDatabase({ getConnection: vi.fn(async () => conn) } as any);
  const failure = new Error('admission rejected');
  await expect(db.transaction(async () => { throw failure; })).rejects.toBe(failure);
  expect(conn.commit).not.toHaveBeenCalled(); expect(conn.rollback).toHaveBeenCalledOnce(); expect(conn.release).toHaveBeenCalledOnce();
});

it('reports connection acquisition time without making diagnostics a transaction dependency', async () => {
  const conn = { query: vi.fn(), beginTransaction: vi.fn(), commit: vi.fn(), rollback: vi.fn(), release: vi.fn() };
  const db = new MysqlDatabase({ getConnection: vi.fn(async () => conn) } as any);
  const observed = vi.fn(() => { throw new Error('metrics unavailable'); });
  await expect(db.transaction(async () => 'saved', { onConnectionWait: observed })).resolves.toBe('saved');
  expect(observed).toHaveBeenCalledWith(expect.any(Number)); expect(conn.commit).toHaveBeenCalledOnce();
});
