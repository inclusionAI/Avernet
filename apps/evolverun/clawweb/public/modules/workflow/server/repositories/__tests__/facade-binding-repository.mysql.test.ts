// @vitest-environment node
import { expect, it, vi } from "vitest";
import { MysqlDatabase } from "@avernet/clawweb-shared/server/db/mysql-database";
import { FacadeBindingRepository } from "../facade-binding-repository.js";

const command = "/launch";
const workflowId = "workflow-a";
const row = { id: 42, command, workflow_id: workflowId, pack_id: "pack-a", remark: "old", gmt_create: 1, gmt_modified: 2 };

function fixture(dialect: "mysql" | "zdas") {
  const connection = {
    beginTransaction: vi.fn(), commit: vi.fn<() => Promise<void>>(), rollback: vi.fn(), release: vi.fn(),
    query: vi.fn<(sql: string, params?: unknown[]) => Promise<unknown>>(),
  };
  const pool = { getConnection: vi.fn(async () => connection), query: vi.fn() };
  const db = new MysqlDatabase(pool as unknown as ConstructorParameters<typeof MysqlDatabase>[0], dialect);
  return { repo: new FacadeBindingRepository(db), connection, pool };
}

it.each(["mysql", "zdas"] as const)("%s locks, updates and reads back the binding on a single transaction connection", async dialect => {
  const { repo, connection, pool } = fixture(dialect);
  const saved = { ...row, remark: "new", gmt_modified: 3 };
  connection.query.mockResolvedValueOnce([[row], []]).mockResolvedValueOnce([{ affectedRows: 1 }, []]).mockResolvedValueOnce([[saved], []]);
  expect(await repo.updateScopedRemark(command, workflowId, "new")).toEqual(saved);
  const scopedLock = expect.stringMatching(/WHERE command = \? AND workflow_id = \? FOR UPDATE$/);
  expect(connection.query.mock.calls).toEqual([
    [scopedLock, [command, workflowId]],
    [expect.stringMatching(/^UPDATE facade_bindings SET remark = \?, gmt_modified = \? WHERE id = \? AND command = \? AND workflow_id = \?$/),
      ["new", expect.any(String), row.id, command, workflowId]],
    [scopedLock, [command, workflowId]],
  ]);
  expect(pool.query).not.toHaveBeenCalled();
  expect(connection.commit).toHaveBeenCalledOnce();
});

it("zdas skips deletion on scope mismatch and fences a matching delete by row and scope", async () => {
  const { repo, connection } = fixture("zdas");
  connection.query.mockResolvedValueOnce([[{ ...row, workflow_id: workflowId.toUpperCase() }], []]);
  await expect(repo.deleteScoped(command, workflowId)).resolves.toBe(false);
  expect(connection.query).toHaveBeenCalledOnce();

  connection.query.mockResolvedValueOnce([[row], []]).mockResolvedValueOnce([{ affectedRows: 1 }, []]);
  await expect(repo.deleteScoped(command, workflowId)).resolves.toBe(true);
  expect(connection.query).toHaveBeenLastCalledWith(
    "DELETE FROM facade_bindings WHERE id = ? AND command = ? AND workflow_id = ?", [row.id, command, workflowId],
  );
});

it("rolls back duplicate creates without attempting an update", async () => {
  const { repo, connection } = fixture("mysql");
  connection.query.mockRejectedValueOnce(Object.assign(new Error("Duplicate command"), { code: "ER_DUP_ENTRY" }));
  await expect(repo.createScoped({ command, workflowId })).resolves.toBeNull();
  expect(connection.query).toHaveBeenCalledExactlyOnceWith(expect.stringMatching(/^INSERT INTO facade_bindings /), [
    command, workflowId, null, null, expect.any(String), expect.any(String),
  ]);
  expect(connection.rollback).toHaveBeenCalledOnce();
  expect(connection.commit).not.toHaveBeenCalled();
});

it("does not acknowledge a scoped write when the transaction cannot commit", async () => {
  const { repo, connection } = fixture("mysql");
  const error = new Error("Commit failed");
  connection.query.mockResolvedValueOnce([[row], []]).mockResolvedValueOnce([{ affectedRows: 1 }, []]);
  connection.commit.mockRejectedValueOnce(error);
  await expect(repo.deleteScoped(command, workflowId)).rejects.toBe(error);
  expect(connection.rollback).toHaveBeenCalledOnce();
});
