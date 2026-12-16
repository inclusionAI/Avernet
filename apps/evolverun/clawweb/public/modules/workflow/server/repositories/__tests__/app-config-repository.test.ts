import Database from 'better-sqlite3';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { APPROVAL_READY_POLLING_KEY, InvalidReadyPollConfig } from '../../config/approval-ready-polling.js';
import { AppConfigDeleteConfirmationRequired, AppConfigRepository } from '../app-config-repository.js';
import { createAIStudioStateFixture } from './aistudio-train-state.fixture.js';
const connections:Database.Database[]=[];
afterEach(() => {for(const raw of connections.splice(0)) raw.close();});
function fixture() {
  const raw=new Database(':memory:'); connections.push(raw); createAIStudioStateFixture(raw);
  const repo=new AppConfigRepository(new SqliteDatabase(raw));
  for(const key of ['aisw:state','aisa:audit','AISW:ci-alias','AISA:ci-alias']) raw.prepare('INSERT INTO cm_app_config(config_key,config_yaml,enabled) VALUES(?,?,?)').run(key,'{}',1);
  return {raw,repo};
}
describe('generic config reserved AIStudio namespace isolation', () => {
  it('excludes reserved rows even if enabled and requested via an empty/broad prefix', async () => {
    const {repo}=fixture(); await repo.create({config_key:'normal',config_yaml:'value: ok'});
    expect((await repo.listAll()).map(r => r.config_key)).toEqual(['normal']);
    expect((await repo.listAll(true)).map(r => r.config_key)).toEqual(['normal']);
    expect((await repo.listByPrefix('')).map(r => r.config_key)).toEqual(['normal']);
    expect(await repo.listByPrefix('ais')).toEqual([]);
    for(const key of ['aisw:state','aisa:audit','AISW:ci-alias','AISA:ci-alias']) expect(await repo.findByKey(key)).toBeNull();
  });
  it.each(['aisw:new','aisa:new','AISW:new','AISA:new'])('rejects every generic writer before touching reserved key %s', async key => {
    const {repo,raw}=fixture(); const before=raw.prepare('SELECT * FROM cm_app_config').all();
    await expect(repo.create({config_key:key,config_yaml:'{}'})).rejects.toThrow(/reserved/i);
    await expect(repo.update(key,{config_yaml:'{}'})).rejects.toThrow(/reserved/i);
    await expect(repo.delete(key)).rejects.toThrow(/reserved/i);
    for(const expectedVersion of [0,1]) await expect(repo.compareAndSet(key,{configYaml:'{}',enabled:true,updatedBy:'user',expectedVersion})).rejects.toThrow(/reserved/i);
    expect(raw.prepare('SELECT * FROM cm_app_config').all()).toEqual(before);
  });
  it('preserves generic CRUD, literal prefix escaping and version CAS for normal config', async () => {
    const {repo}=fixture(); await repo.create({config_key:'normal_%',config_yaml:'a: 1'});
    expect(await repo.listByPrefix('normal_%')).toHaveLength(1);
    expect((await repo.update('normal_%',{enabled:0}))!.version).toBe(2);
    const input={configYaml:'a: 2',enabled:true,updatedBy:'user',expectedVersion:2};
    expect((await repo.compareAndSet('normal_%',input)).version).toBe(3);
    await expect(repo.compareAndSet('normal_%',input)).rejects.toThrow('SETTINGS_CONFLICT');
    expect(await repo.delete('normal_%')).toBe(true); expect(await repo.findByKey('normal_%')).toBeNull();
  });
});

// Model a MySQL installation whose key lookup and ordinary text comparisons ignore case.
function readyPollFixture(collation: 'NOCASE' | 'RTRIM' = 'NOCASE') {
  const raw = new Database(':memory:');
  connections.push(raw);
  raw.exec(`CREATE TABLE cm_app_config (
    id INTEGER PRIMARY KEY, config_key TEXT COLLATE ${collation} NOT NULL UNIQUE,
    config_yaml TEXT COLLATE NOCASE NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1, description TEXT, updated_by TEXT, gmt_create INTEGER, gmt_modified INTEGER
  )`);
  const db = new SqliteDatabase(raw);
  return { raw, db, repo: new AppConfigRepository(db) };
}

describe('approvalReadyPolling write validation', () => {
  const key = APPROVAL_READY_POLLING_KEY;
  const off = 'false';
  const ready = 'true';
  const invalid = 'mode: ready\nbots: all\nglobal: true'; // Provisional mapping must never opt in.

  it('validates creates and replacements even through a case-insensitive key alias', async () => {
    const { repo } = readyPollFixture();
    const alias = key.toUpperCase();
    await expect(repo.create({ config_key: key, config_yaml: invalid })).rejects.toThrow(/approvalReadyPolling/);
    await expect(repo.create({ config_key: alias, config_yaml: ready })).rejects.toThrow(/approvalReadyPolling/);
    await expect(repo.create({ config_key: alias, config_yaml: invalid })).rejects.toThrow(/approvalReadyPolling/);
    expect(await repo.findByKey(key)).toBeNull();
    const original = await repo.create({ config_key: key, config_yaml: off });
    await expect(repo.update(alias, { config_yaml: invalid, enabled: 0 })).rejects.toThrow(/approvalReadyPolling/);
    expect(await repo.findByKey(key)).toEqual(original);
    expect(await repo.update(alias, { config_yaml: ready })).toMatchObject({ config_yaml: ready, version: 2 });
  });

  it('gives the host the same typed validation error for malformed creates, updates and CAS', async () => {
    const { repo } = readyPollFixture();
    await expect(repo.create({ config_key: key, config_yaml: invalid })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    const original = await repo.create({ config_key: key, config_yaml: off });
    await expect(repo.update(key, { config_yaml: '[' })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    await expect(repo.update(key, { enabled: 2 })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    for (const expectedVersion of [0, 1]) {
      await expect(repo.compareAndSet(key, { configYaml: invalid, enabled: false, updatedBy: 'operator', expectedVersion }))
        .rejects.toMatchObject({ code: 'INVALID_APPROVAL_READY_POLLING' });
    }
    expect(await repo.findByKey(key)).toEqual(original);
  });

  it('can disable a provisional row but cannot re-enable it without an explicit boolean', async () => {
    const { raw, repo } = readyPollFixture();
    raw.prepare('INSERT INTO cm_app_config(config_key, config_yaml) VALUES (?, ?)').run(key, invalid);
    const disabled = await repo.update(key, { enabled: 0 });
    expect(disabled).toMatchObject({ config_yaml: invalid, enabled: 0, version: 2 });
    await expect(repo.update(key.toUpperCase(), { enabled: 1 })).rejects.toThrow(/approvalReadyPolling/);
    expect(await repo.findByKey(key)).toEqual(disabled);
    expect(await repo.update(key, { config_yaml: ready, enabled: 1 }))
      .toMatchObject({ id: disabled!.id, config_yaml: ready, enabled: 1, version: 3 });
  });

  it('does not claim to enable a legacy noncanonical row using the canonical key', async () => {
    const { raw, repo } = readyPollFixture();
    raw.prepare('INSERT INTO cm_app_config(config_key, config_yaml) VALUES (?, ?)').run(key.toUpperCase(), invalid);
    const disabled = await repo.update(key, { enabled: 0 });
    await expect(repo.update(key, { enabled: 1 })).rejects.toThrow(/approvalReadyPolling/);
    await expect(repo.compareAndSet(key, { configYaml: ready, enabled: true, updatedBy: 'operator', expectedVersion: 2 }))
      .rejects.toThrow('SETTINGS_CONFLICT');
    expect(await repo.findByKey(key)).toEqual(disabled);
  });

  it('can enable valid stored YAML without replacing it', async () => {
    const { repo } = readyPollFixture();
    await repo.compareAndSet(key, { configYaml: ready, enabled: false, updatedBy: 'operator', expectedVersion: 0 });
    expect(await repo.update(key, { enabled: 1 })).toMatchObject({ config_yaml: ready, enabled: 1, version: 2 });
  });

  it('does not enable a different YAML value than the one it validated', async () => {
    const { raw, db, repo } = readyPollFixture();
    await repo.create({ config_key: key, config_yaml: ready });
    await repo.update(key, { enabled: 0 });
    const exec = db.exec.bind(db);
    const changed = 'TRUE'; // Still true, but not the exact stored bytes that were validated.
    vi.spyOn(db, 'exec').mockImplementationOnce((sql, params) => {
      raw.prepare('UPDATE cm_app_config SET config_yaml = ? WHERE config_key = ?').run(changed, key);
      return exec(sql, params);
    });
    await expect(repo.update(key, { enabled: 1 })).rejects.toThrow('SETTINGS_CONFLICT');
    expect(await repo.findByKey(key)).toMatchObject({ config_yaml: changed, enabled: 0, version: 2 });
  });

  it('validates both CAS branches, including disabled writes, without changing version on rejection', async () => {
    const { repo } = readyPollFixture();
    const alias = key.toUpperCase();
    const initial = { enabled: false, updatedBy: 'operator', expectedVersion: 0 };
    await expect(repo.compareAndSet(key, { ...initial, configYaml: invalid })).rejects.toThrow(/approvalReadyPolling/);
    await expect(repo.compareAndSet(alias, { ...initial, configYaml: ready })).rejects.toThrow(/approvalReadyPolling/);
    await expect(repo.compareAndSet(alias, { ...initial, configYaml: invalid })).rejects.toThrow(/approvalReadyPolling/);
    expect(await repo.findByKey(key)).toBeNull();
    const original = await repo.compareAndSet(key, { ...initial, configYaml: off });
    const next = { ...initial, expectedVersion: 1 };
    await expect(repo.compareAndSet(alias, { ...next, configYaml: invalid })).rejects.toThrow(/approvalReadyPolling/);
    expect(await repo.findByKey(key)).toEqual(original);
    expect(await repo.compareAndSet(alias, { ...next, configYaml: ready, enabled: true }))
      .toMatchObject({ config_yaml: ready, enabled: 1, version: 2 });
  });

  it('replaces a provisional canonical row in place and atomically enables it with CAS', async () => {
    const { raw, repo } = readyPollFixture();
    raw.prepare('INSERT INTO cm_app_config(id, config_key, config_yaml, enabled, version) VALUES (?, ?, ?, ?, ?)')
      .run(10, key, invalid, 0, 4);
    const enabled = await repo.compareAndSet(key, { configYaml: ready, enabled: true, updatedBy: 'operator', expectedVersion: 4 });
    expect(enabled).toMatchObject({ id: 10, config_key: key, config_yaml: 'true', enabled: 1, version: 5 });
    expect(await repo.compareAndSet(key, { configYaml: off, enabled: true, updatedBy: 'operator', expectedVersion: 5 }))
      .toMatchObject({ id: 10, config_yaml: 'false', enabled: 1, version: 6 });
    expect(await repo.listAll()).toHaveLength(1);
  });

  it.each(['"true"', '*switch', 'approvalReadyPolling: true'])('rejects %s from every managed configuration writer', async configYaml => {
    const { repo } = readyPollFixture();
    await expect(repo.create({ config_key: key, config_yaml: configYaml })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    const write = { configYaml, enabled: true, updatedBy: 'operator' };
    await expect(repo.compareAndSet(key, { ...write, expectedVersion: 0 })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    const original = await repo.create({ config_key: key, config_yaml: off });
    await expect(repo.update(key, { config_yaml: configYaml })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    await expect(repo.compareAndSet(key, { ...write, expectedVersion: original.version })).rejects.toBeInstanceOf(InvalidReadyPollConfig);
    expect(await repo.findByKey(key)).toEqual(original);
  });

  it('rejects a padded insert without rolling back unrelated writes in an enclosing transaction', async () => {
    const { db, repo } = readyPollFixture('RTRIM');
    await db.transaction(async tx => {
      const scoped = new AppConfigRepository(tx);
      // A second operation on this same handle completes between the insert and the collation check.
      const exec = tx.exec.bind(tx);
      vi.spyOn(tx, 'exec').mockImplementation(async (sql, params) => {
        const result = await exec(sql, params);
        if (sql.startsWith('INSERT') && params?.[0] === key + ' ') {
          await scoped.create({ config_key: 'normal', config_yaml: invalid });
        }
        return result;
      });
      await expect(scoped.create({ config_key: key + ' ', config_yaml: ready })).rejects.toThrow(/approvalReadyPolling/);
    });
    expect(await repo.findByKey(key)).toBeNull();
    expect(await repo.findByKey('normal')).toMatchObject({ config_yaml: invalid });
    const original = await repo.create({ config_key: key, config_yaml: ready });
    await expect(repo.compareAndSet(key + ' ', { configYaml: invalid, enabled: true, updatedBy: 'operator', expectedVersion: 1 }))
      .rejects.toThrow(/approvalReadyPolling/);
    expect(await repo.findByKey(key)).toEqual(original);
  });

  it('leaves a case-distinct key alone on a binary column', async () => {
    const { repo } = fixture();
    const distinct = key.toUpperCase();
    await repo.create({ config_key: key, config_yaml: ready });
    await repo.create({ config_key: distinct, config_yaml: invalid });
    expect(await repo.update(distinct, { enabled: 1 })).toMatchObject({ config_yaml: invalid, version: 2 });
    expect(await repo.compareAndSet(distinct, { configYaml: invalid, enabled: false, updatedBy: 'operator', expectedVersion: 2 }))
      .toMatchObject({ config_key: distinct, version: 3 });
    expect(await repo.findByKey(key)).toMatchObject({ config_yaml: ready, version: 1 });
  });

  it('leaves unrelated config keys opaque to the polling parser', async () => {
    const { repo } = fixture();
    const other = key + 'Backup';
    await repo.create({ config_key: other, config_yaml: invalid });
    expect(await repo.update(other, { config_yaml: '[', enabled: 1 })).toMatchObject({ config_yaml: '[', version: 2 });
    expect(await repo.compareAndSet(other, { configYaml: invalid, enabled: true, updatedBy: 'operator', expectedVersion: 2 }))
      .toMatchObject({ config_yaml: invalid, version: 3 });
  });
});

describe('approvalReadyPolling alias deletion', () => {
  const key = APPROVAL_READY_POLLING_KEY;
  const alias = key.toUpperCase();

  it('requires confirmation for the alias and never treats the canonical key as that alias', async () => {
    const { raw, repo } = readyPollFixture();
    raw.prepare('INSERT INTO cm_app_config(id, config_key, config_yaml) VALUES (42, ?, ?)').run(alias, 'false');
    await expect(repo.delete(alias)).rejects.toBeInstanceOf(AppConfigDeleteConfirmationRequired);
    await expect(repo.delete(alias, NaN)).rejects.toBeInstanceOf(AppConfigDeleteConfirmationRequired);
    expect(await repo.delete(key)).toBe(false);
    expect(await repo.delete(key, 42)).toBe(false);
    expect(await repo.delete(alias, 43)).toBe(false);
    expect(await repo.findByKey(key)).toMatchObject({ config_key: alias, id: 42 });
    expect(await repo.delete(alias, 42)).toBe(true);
    expect(await repo.findByKey(key)).toBeNull();
  });

  it('requires confirmation for a Unicode alias resolved by the database', async () => {
    const { raw, repo } = readyPollFixture();
    const storedAlias = 'approvalReadyPollıng';
    raw.prepare('INSERT INTO cm_app_config(id, config_key, config_yaml) VALUES (42, ?, ?)').run(storedAlias, 'false');
    const find = repo.findByKey.bind(repo);
    vi.spyOn(repo, 'findByKey').mockImplementation(k => find(k === key ? storedAlias : k));
    await expect(repo.delete(storedAlias)).rejects.toBeInstanceOf(AppConfigDeleteConfirmationRequired);
    expect(await repo.delete(storedAlias, 42)).toBe(true);
    expect(await find(storedAlias)).toBeNull();
  });

  it.each([
    { storedKey: key, id: 43 }, { storedKey: alias, id: 43 }, { storedKey: key, id: 42 },
  ])('protects an intervening $storedKey row #$id with spelling and ID checked in the DELETE', async ({ storedKey, id }) => {
    const { raw, db, repo } = readyPollFixture();
    const seed = raw.prepare('INSERT INTO cm_app_config(id, config_key, config_yaml) VALUES (?, ?, ?)');
    seed.run(42, alias, 'false');
    const confirmed = await repo.findByKey(alias);
    const lookups = vi.spyOn(db, 'query');
    const exec = db.exec.bind(db);
    const deletion = vi.spyOn(db, 'exec').mockImplementationOnce((sql, params) => {
      raw.prepare('DELETE FROM cm_app_config WHERE id = 42').run();
      seed.run(id, storedKey, 'true');
      return exec(sql, params);
    });
    expect(confirmed).toMatchObject({ id: 42, config_key: alias });
    expect(await repo.delete(confirmed!.config_key, confirmed!.id)).toBe(false);
    expect(deletion).toHaveBeenCalledTimes(1);
    expect(lookups).not.toHaveBeenCalled();
    expect(await repo.findByKey(key)).toMatchObject({ id, config_key: storedKey, config_yaml: 'true' });
  });
});
