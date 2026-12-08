/**
 * Repository for workflow_notification_configs table — per-workflow DingTalk failure notification settings.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { WorkflowNotificationEvent } from "../contracts/workflow-notification-events.js";

export type NotificationConfigRow = {
  id: number;
  workflow_id: string;
  robot_code: string;
  app_secret: string;
  on_failure_users: string; // JSON array
  on_failure_groups: string; // JSON array
  on_failure_message_title: string | null;
  on_failure_message_include_run_link: number;
  /** JSON array of DingTalkNotifyEvent values. Null means legacy mode. */
  notify_on: string | null;
  /** JSON object of per-event options keyed by event name. */
  event_options: string | null;
  gmt_create: number;
  gmt_modified: number;
};

export type DingTalkNotifyEvent = WorkflowNotificationEvent;

export type DingTalkEventOptions = {
  title?: string;
  includeRunLink?: boolean;
  includeNodeOutput?: boolean;
  maxOutputFields?: number;
  maxOutputValueLen?: number;
};

export type NotificationConfigUpsert = {
  robotCode: string;
  /** Required on creation, omitted on an edit to preserve the stored value. */
  appSecret?: string;
  onFailureUsers: Array<{ userId: string; name?: string }>;
  onFailureGroups: Array<{ openConversationId: string; name?: string }>;
  onFailureMessageTitle?: string | null;
  onFailureMessageIncludeRunLink: boolean;
  notifyOn?: DingTalkNotifyEvent[];
  eventOptions?: Partial<Record<DingTalkNotifyEvent, DingTalkEventOptions>>;
};

export class MissingNotificationSecretError extends Error {
  constructor() {
    super("appSecret is required when no notification secret is configured");
    this.name = "MissingNotificationSecretError";
  }
}

const SELECT_COLUMNS = "id, workflow_id, robot_code, app_secret, on_failure_users, on_failure_groups, on_failure_message_title, on_failure_message_include_run_link, notify_on, event_options, gmt_create, gmt_modified" as const;

export class WorkflowNotificationConfigRepository {
  constructor(private db: IDatabase) {}

  async findByWorkflowId(workflowId: string): Promise<NotificationConfigRow | null> {
    const rows = await this.db.query<NotificationConfigRow>(
      `SELECT ${SELECT_COLUMNS} FROM workflow_notification_configs WHERE workflow_id = ?`,
      [workflowId],
    );
    return rows[0] ?? null;
  }

  async upsert(workflowId: string, data: NotificationConfigUpsert): Promise<NotificationConfigRow> {
    const now = this.db.dialect.now();
    const robotCode = data.robotCode;
    const appSecret = data.appSecret;
    const usersJson = JSON.stringify(data.onFailureUsers);
    const groupsJson = JSON.stringify(data.onFailureGroups);
    const messageTitle = data.onFailureMessageTitle ?? null;
    const includeRunLink = data.onFailureMessageIncludeRunLink ? 1 : 0;
    const notifyOn = data.notifyOn === undefined ? null : JSON.stringify(data.notifyOn);
    const eventOptions = data.eventOptions && Object.keys(data.eventOptions).length > 0 ? JSON.stringify(data.eventOptions) : null;

    const existing = await this.findByWorkflowId(workflowId);

    if (existing) {
      if (appSecret === undefined && !existing.app_secret) throw new MissingNotificationSecretError();
      // Leave the original secret in the database when omitted, even if a
      // concurrent request rotates it between the lookup and this write.
      const updated = await this.db.exec(
        `UPDATE workflow_notification_configs
         SET robot_code = ?, app_secret = COALESCE(?, app_secret), on_failure_users = ?, on_failure_groups = ?,
             on_failure_message_title = ?, on_failure_message_include_run_link = ?,
             notify_on = ?, event_options = ?, gmt_modified = ?
         WHERE workflow_id = ?`,
        [robotCode, appSecret ?? null, usersJson, groupsJson, messageTitle, includeRunLink, notifyOn, eventOptions, now, workflowId],
      );
      if (!updated.affectedRows) throw new Error("Notification config was not updated");
      const result = await this.findByWorkflowId(workflowId);
      if (!result) throw new Error("Notification config disappeared during update");
      return result;
    }

    if (appSecret === undefined) throw new MissingNotificationSecretError();
    const inserted = await this.db.exec(
      `INSERT INTO workflow_notification_configs
         (workflow_id, robot_code, app_secret, on_failure_users, on_failure_groups,
          on_failure_message_title, on_failure_message_include_run_link, notify_on, event_options, gmt_create, gmt_modified)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      [workflowId, robotCode, appSecret, usersJson, groupsJson, messageTitle, includeRunLink, notifyOn, eventOptions, now, now],
    );

    if (inserted.affectedRows !== 1) throw new Error("Notification config was not inserted");
    const result = await this.findByWorkflowId(workflowId);
    if (!result) throw new Error("Notification config disappeared during creation");
    return result;
  }

  async delete(workflowId: string): Promise<boolean> {
    const result = await this.db.exec(
      "DELETE FROM workflow_notification_configs WHERE workflow_id = ?",
      [workflowId],
    );
    return result.affectedRows > 0;
  }

  /** Cascade update workflow_id when a workflow is renamed */
  async updateWorkflowId(oldWorkflowId: string, newWorkflowId: string): Promise<void> {
    await this.db.exec(
      "UPDATE workflow_notification_configs SET workflow_id = ? WHERE workflow_id = ?",
      [newWorkflowId, oldWorkflowId],
    );
  }
}
