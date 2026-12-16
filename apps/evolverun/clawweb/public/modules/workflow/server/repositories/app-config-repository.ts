/**
 * Repository for cm_app_config table — DB-stored ClawMind application configuration.
 *
 * Each row stores one top-level YAML config value: generally a mapping (e.g.
 * "execution"), or a direct boolean scalar for approvalReadyPolling.
 * The local application.yaml retains only bootstrap sections (api, database).
 */
import type { ExecResult, IDatabase } from "@avernet/clawweb-shared/server/db";
import { exactText } from "@avernet/clawweb-shared/server/db/exact-text";
import { APPROVAL_READY_POLLING_KEY, InvalidReadyPollConfig, parseReadyPollYaml } from "../config/approval-ready-polling.js";

import { assertNormalConfigKey, isReservedAIStudioKey, NORMAL_CONFIG_SQL } from './aistudio-train-state.js';

export type AppConfigRow = {
  id: number;
  config_key: string;
  config_yaml: string;
  version: number;
  enabled: number;
  description: string | null;
  updated_by: string | null;
  gmt_create: number | string;
  gmt_modified: number | string;
};

export type CreateAppConfigInput = {
  config_key: string;
  config_yaml: string;
  description?: string;
  updated_by?: string;
};

export type UpdateAppConfigInput = {
  config_yaml?: string;
  enabled?: number;
  description?: string;
  updated_by?: string;
};

const SELECT_COLUMNS = `id, config_key, config_yaml, version, enabled, description, updated_by, gmt_create, gmt_modified`;

// Only case variants, padded strings and non-ASCII/control characters can be
// aliases of this ASCII key. Let the column's actual collation decide those.
function mightAliasReadyPoll(key: string): boolean {
  return key !== APPROVAL_READY_POLLING_KEY &&
    (key.toLowerCase() === APPROVAL_READY_POLLING_KEY.toLowerCase() || /[^!-~]/u.test(key));
}

export class AppConfigDeleteConfirmationRequired extends Error {
  readonly code = 'APP_CONFIG_DELETE_EXPECTED_ID_REQUIRED';

  constructor() {
    super('A positive safe integer expectedId from the confirmed row is required');
    this.name = 'AppConfigDeleteConfirmationRequired';
  }
}

export class AppConfigRepository {
  constructor(private db: IDatabase) {}

  async listAll(enabledOnly = false): Promise<AppConfigRow[]> {
    const sql = enabledOnly
      ? `SELECT ${SELECT_COLUMNS} FROM cm_app_config WHERE enabled = 1 AND ${NORMAL_CONFIG_SQL} ORDER BY config_key`
      : `SELECT ${SELECT_COLUMNS} FROM cm_app_config WHERE ${NORMAL_CONFIG_SQL} ORDER BY config_key`;
    return this.db.query<AppConfigRow>(sql);
  }

  async findByKey(configKey: string): Promise<AppConfigRow | null> {
    if (isReservedAIStudioKey(configKey)) return null;
    const rows = await this.db.query<AppConfigRow>(
      `SELECT ${SELECT_COLUMNS} FROM cm_app_config WHERE config_key = ? AND ${NORMAL_CONFIG_SQL}`,
      [configKey],
    );
    return rows[0] ?? null;
  }

  async create(input: CreateAppConfigInput): Promise<AppConfigRow> {
    assertNormalConfigKey(input.config_key);
    const now = this.db.dialect.now();
    await this.insertConfig(input.config_key, input.config_yaml, db => db.exec(
      `INSERT INTO cm_app_config (config_key, config_yaml, version, enabled, description, updated_by, gmt_create, gmt_modified)
       VALUES (?, ?, 1, 1, ?, ?, ?, ?)`,
      [
        input.config_key,
        input.config_yaml,
        input.description ?? null,
        input.updated_by ?? null,
        now,
        now,
      ],
    ));
    const result = await this.findByKey(input.config_key);
    return result!;
  }

  private async insertConfig(key: string, yaml: string, insert: (db: IDatabase) => Promise<ExecResult>): Promise<void> {
    if (key === APPROVAL_READY_POLLING_KEY) parseReadyPollYaml(yaml);
    if (!mightAliasReadyPoll(key)) {
      await insert(this.db);
      return;
    }
    // Ask the column itself whether the new spelling occupies the canonical
    // slot. Remove only our insert, even if an enclosing transaction catches
    // the error. A distinct key on a binary column is left untouched.
    await this.db.transaction(async tx => {
      const { insertId } = await insert(tx);
      const canonical = await new AppConfigRepository(tx).findByKey(APPROVAL_READY_POLLING_KEY);
      if (canonical && canonical.id === insertId) {
        await tx.exec('DELETE FROM cm_app_config WHERE id = ? AND config_key = ?', [insertId, APPROVAL_READY_POLLING_KEY]);
        throw new InvalidReadyPollConfig(`Use the exact config key ${APPROVAL_READY_POLLING_KEY}`);
      }
    });
  }

  async update(configKey: string, input: UpdateAppConfigInput): Promise<AppConfigRow | null> {
    assertNormalConfigKey(configKey);
    const existing = await this.findByKey(configKey);
    if (!existing) return null;

    const now = this.db.dialect.now();
    const sets: string[] = [];
    const values: unknown[] = [];

    const readyPoll = existing.config_key === APPROVAL_READY_POLLING_KEY;
    if (readyPoll && input.enabled !== undefined && input.enabled !== 0 && input.enabled !== 1) {
      throw new InvalidReadyPollConfig('approvalReadyPolling enabled must be 0 or 1');
    }
    const enabling = input.enabled !== undefined && input.enabled !== 0;
    if (!readyPoll && configKey === APPROVAL_READY_POLLING_KEY && (enabling || input.config_yaml !== undefined)) {
      throw new InvalidReadyPollConfig(`Replace the noncanonical row with the exact config key ${APPROVAL_READY_POLLING_KEY}`);
    }
    const enablingStoredYaml = readyPoll && input.config_yaml === undefined && enabling;
    if (readyPoll && input.config_yaml !== undefined) parseReadyPollYaml(input.config_yaml);
    // In particular, enabling an old provisional mapping requires a replacement
    // boolean in the same write. Disabling the row does not require repair.
    if (enablingStoredYaml) parseReadyPollYaml(existing.config_yaml);

    if (input.config_yaml !== undefined) {
      sets.push("config_yaml = ?");
      values.push(input.config_yaml);
    }
    if (input.enabled !== undefined) {
      sets.push("enabled = ?");
      values.push(input.enabled);
    }
    if (input.description !== undefined) {
      sets.push("description = ?");
      values.push(input.description);
    }
    if (input.updated_by !== undefined) {
      sets.push("updated_by = ?");
      values.push(input.updated_by);
    }

    if (sets.length === 0) return existing;

    // Optimistic lock: increment version; application-layer gmt_modified (no trigger)
    sets.push("version = ?");
    values.push(existing.version + 1);
    sets.push("gmt_modified = ?");
    values.push(now);
    values.push(configKey);

    // An enable-only write must still target the exact YAML that passed validation.
    let guard = '';
    if (readyPoll || configKey === APPROVAL_READY_POLLING_KEY || mightAliasReadyPoll(configKey)) {
      // A rename after the read must not change which policy this write targets.
      guard += ` AND ${exactText(this.db, "config_key")} = ${exactText(this.db, "?")}`;
      values.push(existing.config_key);
    }
    if (enablingStoredYaml) {
      guard += ` AND ${exactText(this.db, "config_yaml")} = ${exactText(this.db, "?")}`;
      values.push(existing.config_yaml);
    }
    const result = await this.db.exec(
      `UPDATE cm_app_config SET ${sets.join(", ")} WHERE config_key = ? AND ${NORMAL_CONFIG_SQL}${guard}`,
      values,
    );
    if (guard && result.affectedRows !== 1) throw new Error("SETTINGS_CONFLICT");
    return this.findByKey(configKey);
  }

  async listWorkflowIds(): Promise<string[]> {
    return (await this.db.query<{ workflow_id: string }>('SELECT workflow_id FROM workflow_specs ORDER BY workflow_id')).map(row => row.workflow_id);
  }

  async listByPrefix(prefix: string): Promise<AppConfigRow[]> {
    const escaped = prefix.replaceAll('!', '!!').replaceAll('_', '!_').replaceAll('%', '!%');
    return this.db.query<AppConfigRow>(`SELECT ${SELECT_COLUMNS} FROM cm_app_config WHERE config_key LIKE ? ESCAPE '!' AND ${NORMAL_CONFIG_SQL} ORDER BY config_key`, [escaped + '%']);
  }

  /** Policy writes are one CAS, including enabled, so readers never see a newly-created enabled default. */
  async compareAndSet(key: string, input: { configYaml: string; enabled: boolean; updatedBy: string; expectedVersion: number }): Promise<AppConfigRow> {
    assertNormalConfigKey(key);
    return this.db.transaction(async tx => {
      const now = tx.dialect.now();
      if (input.expectedVersion === 0) {
        try {
          await new AppConfigRepository(tx).insertConfig(key, input.configYaml, db => db.exec(`INSERT INTO cm_app_config (config_key, config_yaml, version, enabled, updated_by, gmt_create, gmt_modified)
            VALUES (?, ?, 1, ?, ?, ?, ?)`, [key, input.configYaml, input.enabled ? 1 : 0, input.updatedBy, now, now]));
        } catch (error) {
          if (error instanceof InvalidReadyPollConfig) throw error;
          if ((await new AppConfigRepository(tx).findByKey(key))) throw new Error('SETTINGS_CONFLICT');
          throw error;
        }
      } else {
        let keyGuard = '';
        const params: unknown[] = [input.configYaml, input.enabled ? 1 : 0, input.updatedBy, now, key, input.expectedVersion];
        if (key === APPROVAL_READY_POLLING_KEY) {
          parseReadyPollYaml(input.configYaml);
          keyGuard = ` AND ${exactText(tx, "config_key")} = ${exactText(tx, "?")}`;
          params.push(key);
        } else if (mightAliasReadyPoll(key)) {
          const row = await new AppConfigRepository(tx).findByKey(key);
          if (!row) throw new Error('SETTINGS_CONFLICT');
          if (row.config_key === APPROVAL_READY_POLLING_KEY) parseReadyPollYaml(input.configYaml);
          keyGuard = ` AND ${exactText(tx, "config_key")} = ${exactText(tx, "?")}`;
          params.push(row.config_key);
        }
        const changed = await tx.exec(`UPDATE cm_app_config SET config_yaml = ?, enabled = ?, updated_by = ?, version = version + 1, gmt_modified = ?
          WHERE config_key = ? AND version = ? AND ${NORMAL_CONFIG_SQL}${keyGuard}`, params);
        if (changed.affectedRows !== 1) throw new Error('SETTINGS_CONFLICT');
      }
      const row = await new AppConfigRepository(tx).findByKey(key);
      if (!row) throw new Error('SETTINGS_WRITE_LOST');
      return row;
    });
  }

  async delete(configKey: string, expectedId?: number): Promise<boolean> {
    assertNormalConfigKey(configKey);
    let guard = '';
    const params: unknown[] = [configKey, configKey];
    if (expectedId !== undefined) {
      if (!Number.isSafeInteger(expectedId) || expectedId <= 0) throw new AppConfigDeleteConfirmationRequired();
      guard = ' AND id = ?';
      params.push(expectedId);
    } else if (configKey !== APPROVAL_READY_POLLING_KEY) {
      if (mightAliasReadyPoll(configKey) &&
          (configKey.trimEnd().toLowerCase() === APPROVAL_READY_POLLING_KEY.toLowerCase() ||
            (await this.findByKey(APPROVAL_READY_POLLING_KEY))?.config_key === configKey)) {
        throw new AppConfigDeleteConfirmationRequired();
      }
      // The preflight is only for reporting the missing confirmation. The
      // DELETE itself must refuse an unconfirmed alias even if the row changes.
      guard = ' AND config_key <> ?';
      params.push(APPROVAL_READY_POLLING_KEY);
    }
    // Never use a collation-resolved spelling or ID as the delete target.
    const result = await this.db.exec(
      `DELETE FROM cm_app_config WHERE config_key = ? AND ${exactText(this.db, 'config_key')} = ${exactText(this.db, '?')}
        AND ${NORMAL_CONFIG_SQL}${guard}`,
      params,
    );
    return result.affectedRows > 0;
  }
}
