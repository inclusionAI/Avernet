import type { IDatabase, Row } from "@avernet/clawweb-shared/server/db";

export async function queryArchiveFlowEvents(db: IDatabase, flowId: string): Promise<Row[]> {
  const rows = await db.query<Row>("SELECT * FROM flow_events WHERE flow_id = ? ORDER BY time", [flowId]).catch((): Row[] => []);
  // Match Workflow's private recovery journal namespaces without a reverse module dependency.
  return rows.filter(row => {
    const type = typeof row.event_type === "string" ? row.event_type.toLowerCase() : "";
    const id = typeof row.event_id === "string" ? row.event_id.toLowerCase() : "";
    return type !== "run_recovery_launch_registered" && type !== "run_recovery_retry_granted"
      && !id.startsWith("cortex-launch-origin:v1:") && !id.startsWith("cortex-retry-granted:v1:");
  });
}
