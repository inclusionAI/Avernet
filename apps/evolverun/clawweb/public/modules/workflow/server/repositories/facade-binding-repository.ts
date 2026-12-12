/**
 * Repository for facade_bindings table — slash command to workflow bindings.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";

export type FacadeBindingRow = {
  id: number;
  command: string;
  workflow_id: string;
  pack_id: string | null;
  remark: string | null;
  gmt_create: number;
  gmt_modified: number;
};

export type FacadeBindingInsert = {
  command: string;
  workflowId: string;
  packId?: string | null;
  remark?: string | null;
};

export class FacadeBindingRepository {
  constructor(private db: IDatabase) {}

  async listAll(): Promise<FacadeBindingRow[]> {
    return this.db.query<FacadeBindingRow>(
      "SELECT id, command, workflow_id, pack_id, remark, gmt_create, gmt_modified FROM facade_bindings ORDER BY command",
    );
  }

  async findByCommand(command: string): Promise<FacadeBindingRow | null> {
    const rows = await this.db.query<FacadeBindingRow>(
      "SELECT id, command, workflow_id, pack_id, remark, gmt_create, gmt_modified FROM facade_bindings WHERE command = ?",
      [command],
    );
    return rows[0] ?? null;
  }

  async findByWorkflowId(workflowId: string): Promise<FacadeBindingRow[]> {
    // A workflow may accumulate multiple rows when its facade command changes, because
    // `upsert` keys on `command` (the old command's row is not removed). Order by the
    // most-recently-modified row first so callers that take [0] get the current binding.
    return this.db.query<FacadeBindingRow>(
      "SELECT id, command, workflow_id, pack_id, remark, gmt_create, gmt_modified FROM facade_bindings WHERE workflow_id = ? ORDER BY gmt_modified DESC, id DESC",
      [workflowId],
    );
  }

  async upsert(input: FacadeBindingInsert): Promise<FacadeBindingRow> {
    const now = this.db.dialect.now();
    const command = input.command;
    const workflowId = input.workflowId;
    const packId = input.packId ?? null;
    const remark = input.remark ?? null;

    const existing = await this.findByCommand(command);

    if (existing) {
      await this.db.exec(
        "UPDATE facade_bindings SET workflow_id = ?, pack_id = ?, remark = ?, gmt_modified = ? WHERE command = ?",
        [workflowId, packId, remark, now, command],
      );
      return { ...existing, workflow_id: workflowId, pack_id: packId, remark, gmt_modified: now as number };
    }

    await this.db.exec(
      "INSERT INTO facade_bindings (command, workflow_id, pack_id, remark, gmt_create, gmt_modified) VALUES (?, ?, ?, ?, ?, ?)",
      [command, workflowId, packId, remark, now, now],
    );
    const result = await this.findByCommand(command);
    return result!;
  }

  /** Management binding is create-only. The unique command index arbitrates concurrent claims. */
  async createScoped(input: FacadeBindingInsert): Promise<FacadeBindingRow | null> {
    const { command, workflowId } = input;
    const remark = input.remark ?? null, packId = input.packId ?? null;
    try {
      return await this.db.transaction(async tx => {
        const now = tx.dialect.now();
        const result = await tx.exec(
          "INSERT INTO facade_bindings (command, workflow_id, pack_id, remark, gmt_create, gmt_modified) VALUES (?, ?, ?, ?, ?, ?)",
          [command, workflowId, packId, remark, now, now],
        );
        if (result.affectedRows !== 1) throw new Error("Facade binding insert did not persist");
        const row = await new FacadeBindingRepository(tx).findByCommand(command);
        if (!row || row.command !== command || row.workflow_id !== workflowId || row.pack_id !== packId || row.remark !== remark) {
          throw new Error("Facade binding insert could not be confirmed");
        }
        return row;
      });
    } catch (error) {
      const { code, errno } = (error ?? {}) as { code?: string; errno?: number };
      if (code === "SQLITE_CONSTRAINT_UNIQUE" || code === "ER_DUP_ENTRY" || errno === 1062) return null;
      throw error;
    }
  }

  /** Check the exact owner while holding the row lock (SQLite uses BEGIN IMMEDIATE).
   * SQL collation alone is not sufficient to identify a workflow on every database.
   */
  private async findScopedForUpdate(tx: IDatabase, command: string, workflowId: string): Promise<FacadeBindingRow | null> {
    const lock = tx.dialect.driver === "mysql2" ? " FOR UPDATE" : "";
    const rows = await tx.query<FacadeBindingRow>(
      `SELECT id, command, workflow_id, pack_id, remark, gmt_create, gmt_modified FROM facade_bindings WHERE command = ? AND workflow_id = ?${lock}`,
      [command, workflowId],
    );
    const row = rows[0];
    return rows.length === 1 && row.command === command && row.workflow_id === workflowId ? row : null;
  }

  /** Update only a currently owned binding; never recreate it or change its pack. */
  async updateScopedRemark(command: string, workflowId: string, remark: string): Promise<FacadeBindingRow | null> {
    return this.db.transaction(async tx => {
      const existing = await this.findScopedForUpdate(tx, command, workflowId);
      if (!existing) return null;
      if (existing.remark === remark) return existing;
      const result = await tx.exec(
        "UPDATE facade_bindings SET remark = ?, gmt_modified = ? WHERE id = ? AND command = ? AND workflow_id = ?",
        [remark, tx.dialect.now(), existing.id, command, workflowId],
      );
      if (result.affectedRows !== 1) throw new Error("Facade binding update did not persist");
      const row = await this.findScopedForUpdate(tx, command, workflowId);
      if (!row || row.id !== existing.id || row.pack_id !== existing.pack_id || row.remark !== remark) {
        throw new Error("Facade binding update could not be confirmed");
      }
      return row;
    });
  }

  /** A legacy browser transfer must name the previously authorized, still-current binding. */
  async updateAuthorized(input: FacadeBindingInsert, expected: FacadeBindingRow): Promise<FacadeBindingRow | null> {
    return this.db.transaction(async tx => {
      const current = await this.findScopedForUpdate(tx, input.command, expected.workflow_id);
      if (!current || current.id !== expected.id) return null;
      const packId = input.packId === undefined ? current.pack_id : input.packId;
      const remark = input.remark === undefined ? current.remark : input.remark;
      if (current.workflow_id === input.workflowId && current.pack_id === packId && current.remark === remark) return current;
      const result = await tx.exec('UPDATE facade_bindings SET workflow_id = ?, pack_id = ?, remark = ?, gmt_modified = ? WHERE id = ?',
        [input.workflowId, packId, remark, tx.dialect.now(), current.id]);
      if (result.affectedRows !== 1) throw new Error('Facade binding did not persist');
      const actual = await this.findScopedForUpdate(tx, input.command, input.workflowId);
      if (!actual || actual.id !== current.id || actual.pack_id !== packId || actual.remark !== remark) throw new Error('Facade binding write could not be confirmed');
      return actual;
    });
  }

  /** Delete only a binding still owned by the supplied workflow. */
  async deleteScoped(command: string, workflowId: string): Promise<boolean> {
    return this.db.transaction(async tx => {
      const existing = await this.findScopedForUpdate(tx, command, workflowId);
      if (!existing) return false;
      const result = await tx.exec(
        "DELETE FROM facade_bindings WHERE id = ? AND command = ? AND workflow_id = ?",
        [existing.id, command, workflowId],
      );
      if (result.affectedRows !== 1) throw new Error("Facade binding delete did not persist");
      return true;
    });
  }

  async deleteByCommand(command: string): Promise<boolean> {
    const result = await this.db.exec(
      "DELETE FROM facade_bindings WHERE command = ?",
      [command],
    );
    return result.affectedRows > 0;
  }

  async deleteByWorkflowId(workflowId: string): Promise<number> {
    const result = await this.db.exec(
      "DELETE FROM facade_bindings WHERE workflow_id = ?",
      [workflowId],
    );
    return result.affectedRows;
  }

  async findPage(opts: { page: number; pageSize: number; search?: string }): Promise<{ rows: FacadeBindingRow[]; total: number }> {
    const offset = (opts.page - 1) * opts.pageSize;
    const limit = opts.pageSize;

    let whereClause = '';
    const params: unknown[] = [];
    if (opts.search) {
      whereClause = 'WHERE command LIKE ? OR workflow_id LIKE ? OR remark LIKE ?';
      const pattern = `%${opts.search}%`;
      params.push(pattern, pattern, pattern);
    }

    const countRows = await this.db.query<{ cnt: number }>(
      `SELECT COUNT(*) as cnt FROM facade_bindings ${whereClause}`,
      params,
    );
    const total = countRows[0]?.cnt ?? 0;

    const rows = await this.db.query<FacadeBindingRow>(
      `SELECT id, command, workflow_id, pack_id, remark, gmt_create, gmt_modified FROM facade_bindings ${whereClause} ORDER BY gmt_modified DESC LIMIT ? OFFSET ?`,
      [...params, limit, offset],
    );

    return { rows, total };
  }

  /** Cascade update workflow_id when a workflow is renamed */
  async updateWorkflowId(oldWorkflowId: string, newWorkflowId: string): Promise<void> {
    await this.db.exec(
      "UPDATE facade_bindings SET workflow_id = ? WHERE workflow_id = ?",
      [newWorkflowId, oldWorkflowId],
    );
  }
}