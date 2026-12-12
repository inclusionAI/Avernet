use std::collections::HashMap;

use bcs_domain::LedgerSummary;
use bcs_service_api::ChatResponseMode;
use tokio::sync::RwLock;

pub const TASK_TTL_MS: u64 = (2 * 60 + 55) * 60 * 1000;

#[derive(Debug, Clone)]
pub struct TaskEntry {
    pub task_id: String,
    pub assignment_intent_id: Option<String>,
    pub summary: String,
    pub group_id: String,
    pub session_id: Option<String>,
    pub driver_bot: String,
    pub target_bot: String,
    pub target_bot_name: Option<String>,
    pub created_at_ms: u64,
    pub running_at_ms: Option<u64>,
    pub last_activity_at_ms: Option<u64>,
    pub terminal_at_ms: Option<u64>,
    pub cancel_started: bool,
    pub cancel_rejected: bool,
    pub stopped_confirmed: bool,
    pub cancel_reason: Option<String>,
    pub timeout_s: Option<u64>,
    pub response_mode: ChatResponseMode,
    pub status: TaskLedgerStatus,
    /// Durable delivery owns deadlines and status for managed tasks.
    pub managed: bool,
    pub managed_version: u64,
    /// Process-local suppression only. Durable event dedup handles restart replay.
    pub managed_terminal_effects_done: bool,
    pub response_content: String,
    pub terminal_result_delivered: bool,
    response_full_content: String,
    response_strip_prefix: String,
    response_seen_tool_call: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TaskLedgerStatus {
    Queued,
    Dispatched,
    Replied,
    Failed,
    Cancelled,
    TimedOut,
}

impl Default for TaskLedgerStatus {
    fn default() -> Self {
        Self::Dispatched
    }
}

#[derive(Debug, Default)]
pub struct TaskStore {
    tasks: RwLock<HashMap<String, TaskEntry>>,
    aliases: RwLock<HashMap<String, String>>,
}

impl TaskStore {
    pub(crate) async fn finish_managed_terminal_effects(&self, task_id: &str) {
        if let Some(entry) = self.tasks.write().await.get_mut(task_id) {
            entry.managed_terminal_effects_done = true;
        }
    }
    pub(crate) async fn restore_managed(&self, entry: TaskEntry) -> bool {
        let mut tasks = self.tasks.write().await;
        if let Some(existing) = tasks.get_mut(&entry.task_id) {
            if entry.managed_version >= existing.managed_version {
                existing.status = entry.status;
                existing.assignment_intent_id = entry.assignment_intent_id;
                existing.summary = entry.summary;
                existing.managed = true;
                existing.managed_version = entry.managed_version;
            }
            false
        } else {
            tasks.insert(entry.task_id.clone(), entry);
            true
        }
    }
    pub fn new() -> Self {
        Self::default()
    }

    pub async fn register(&self, entry: TaskEntry) {
        let task_id = entry.task_id.clone();
        self.tasks.write().await.insert(task_id, entry);
    }

    /// Keep the successful manager delivery while retrying terminal history;
    /// a database failure must not replay the task-result network operation.
    pub async fn record_terminal_delivery(&self, task_id: &str) {
        if let Some(entry) = self.tasks.write().await.get_mut(task_id) {
            entry.terminal_result_delivered = true;
        }
    }

    pub async fn record_response_text(&self, task_id: &str, text: &str) {
        self.record_response_text_with_final(task_id, text, false).await;
    }

    /// Append one authoritative streaming delta to the task response.
    ///
    /// Unlike [`Self::record_response_text`], this does not try to infer
    /// whether `delta` is a cumulative snapshot. SSE `delta_text` frames are
    /// already incremental, including when MessageTracker starts a new chat
    /// segment after a thinking or approval boundary.
    pub async fn record_response_delta(&self, task_id: &str, delta: &str) {
        if delta.is_empty() {
            return;
        }
        let mut tasks = self.tasks.write().await;
        let Some(entry) = tasks.get_mut(task_id) else {
            return;
        };
        if entry.response_mode == ChatResponseMode::Full {
            return;
        }
        entry.response_full_content.push_str(delta);
        entry.response_content.push_str(delta);
    }

    pub async fn record_final_response_text(&self, task_id: &str, text: &str) {
        self.record_response_text_with_final(task_id, text, true).await;
    }

    async fn record_response_text_with_final(
        &self,
        task_id: &str,
        text: &str,
        is_final: bool,
    ) {
        if text.is_empty() {
            return;
        }
        let mut tasks = self.tasks.write().await;
        let Some(entry) = tasks.get_mut(task_id) else {
            return;
        };
        if entry.response_mode == ChatResponseMode::Full {
            return;
        }
        if !entry.response_seen_tool_call {
            merge_snapshot_or_delta(&mut entry.response_full_content, text);
            entry.response_content = entry.response_full_content.clone();
            return;
        }

        if is_final
            && !entry.response_content.is_empty()
            && text.ends_with(&entry.response_content)
        {
            entry.response_full_content = text.to_string();
            return;
        }

        let window_text = if !entry.response_strip_prefix.is_empty()
            && text.starts_with(&entry.response_strip_prefix)
        {
            text[entry.response_strip_prefix.len()..].to_string()
        } else {
            text.to_string()
        };

        if !entry.response_strip_prefix.is_empty()
            && text.starts_with(&entry.response_strip_prefix)
        {
            entry.response_full_content = text.to_string();
        } else {
            merge_snapshot_or_delta(&mut entry.response_full_content, text);
        }
        merge_snapshot_or_delta(&mut entry.response_content, &window_text);
    }

    pub async fn record_response_tool_call(&self, task_id: &str) {
        let mut tasks = self.tasks.write().await;
        let Some(entry) = tasks.get_mut(task_id) else {
            return;
        };
        if entry.response_mode == ChatResponseMode::Full {
            return;
        }
        entry.response_seen_tool_call = true;
        entry.response_strip_prefix = entry.response_full_content.clone();
        entry.response_content.clear();
    }

    pub async fn register_alias(&self, run_id: String, task_id: String) {
        self.aliases.write().await.insert(run_id, task_id);
    }

    pub async fn register_alias_for_dispatched_target(
        &self,
        task_id: &str,
        run_id: &str,
        bot_id: &str,
    ) -> Option<bool> {
        {
            let mut tasks = self.tasks.write().await;
            let entry = tasks.get_mut(task_id)?;
            if entry.status != TaskLedgerStatus::Dispatched || entry.target_bot != bot_id { return Some(false); }
            let now = chrono::Utc::now().timestamp_millis().max(0) as u64;
            entry.running_at_ms.get_or_insert(now);
            entry.last_activity_at_ms.get_or_insert(now);
        }
        let mut aliases = self.aliases.write().await;
        aliases.insert(run_id.to_string(), task_id.to_string());
        Some(true)
    }

    pub async fn resolve_task_id(&self, run_id: &str) -> Option<String> {
        if self.tasks.read().await.contains_key(run_id) {
            return Some(run_id.to_string());
        }
        self.aliases.read().await.get(run_id).cloned()
    }

    pub async fn is_task_run(&self, run_id: &str) -> bool {
        self.resolve_task_id(run_id).await.is_some()
    }

    pub(crate) async fn known_legacy_intents(&self, prefixes: &[String]) -> Option<Vec<String>> {
        let tasks = self.tasks.read().await;
        if tasks.len() > bcs_service_api::port::repo::message_delivery::TASK_HANDLE_HISTORY_LIMIT {
            return None;
        }
        let ids: std::collections::BTreeSet<_> = tasks.values().filter(|task| !task.managed)
            .filter_map(|task| task.assignment_intent_id.as_deref()?.strip_prefix("bcs_intent_"))
            .filter(|id| prefixes.iter().any(|prefix| id.starts_with(prefix.as_str()))).collect();
        Some(ids.into_iter().map(str::to_owned).collect())
    }

    pub(crate) async fn matching_handles(&self, prefix: &str, cutoff: u64) -> Option<Vec<TaskEntry>> {
        let tasks = self.tasks.read().await;
        if tasks.len() > bcs_service_api::port::repo::message_delivery::TASK_HANDLE_HISTORY_LIMIT {
            return None;
        }
        Some(tasks.values().filter(|entry| {
            !entry.managed && entry.terminal_at_ms.is_none_or(|time| time >= cutoff)
                && (entry.task_id.replace('-', "").to_ascii_lowercase().starts_with(prefix)
                    || entry.assignment_intent_id.as_deref().unwrap_or("").trim_start_matches("bcs_intent_").to_ascii_lowercase().starts_with(prefix))
        }).take(2).cloned().collect())
    }

    pub(crate) async fn record_activity(&self, run_id: &str, bot_id: &str) {
        let Some(id) = self.resolve_task_id(run_id).await else { return; };
        let mut tasks = self.tasks.write().await;
        if let Some(entry) = tasks.get_mut(&id) {
            if entry.target_bot != bot_id { return; }
            let now = chrono::Utc::now().timestamp_millis().max(0) as u64;
            entry.running_at_ms.get_or_insert(now);
            entry.last_activity_at_ms = Some(now);
        }
    }

    pub(crate) async fn begin_cancel(&self, id: &str, reason: &str) -> bool {
        let mut tasks = self.tasks.write().await;
        let Some(entry) = tasks.get_mut(id) else { return false; };
        if entry.cancel_started || !matches!(entry.status, TaskLedgerStatus::Dispatched | TaskLedgerStatus::Queued) { return false; }
        entry.cancel_started = true;
        entry.cancel_reason = Some(reason.into());
        true
    }

    pub(crate) async fn record_stopped(&self, id: &str) {
        if let Some(task) = self.tasks.write().await.get_mut(id) {
            if matches!(task.status, TaskLedgerStatus::Dispatched | TaskLedgerStatus::Queued) { task.stopped_confirmed = true; }
        }
    }

    pub(crate) async fn cancel_rejected(&self, id: &str) {
        if let Some(task) = self.tasks.write().await.get_mut(id) { task.cancel_rejected = true; }
    }

    pub async fn get(&self, task_id: &str) -> Option<TaskEntry> {
        self.tasks.read().await.get(task_id).cloned()
    }

    async fn set_status(&self, task_id: &str, status: TaskLedgerStatus) {
        let mut tasks = self.tasks.write().await;
        let Some(entry) = tasks.get_mut(task_id) else {
            return;
        };
        entry.status = status;
        if !matches!(status, TaskLedgerStatus::Queued | TaskLedgerStatus::Dispatched) {
            entry.terminal_at_ms = Some(chrono::Utc::now().timestamp_millis().max(0) as u64);
        }
    }

    pub async fn mark_replied(&self, task_id: &str) {
        self.set_status(task_id, TaskLedgerStatus::Replied).await;
    }

    pub async fn mark_failed(&self, task_id: &str) {
        self.set_status(task_id, TaskLedgerStatus::Failed).await;
    }

    pub async fn mark_cancelled(&self, task_id: &str) {
        self.set_status(task_id, TaskLedgerStatus::Cancelled).await;
    }

    pub async fn mark_timed_out(&self, task_id: &str) {
        self.set_status(task_id, TaskLedgerStatus::TimedOut).await;
    }

    fn entry_in_scope(entry: &TaskEntry, group_id: &str, session_id: Option<&str>) -> bool {
        if entry.group_id != group_id {
            return false;
        }
        match session_id {
            Some(session_id) => entry.session_id.as_deref() == Some(session_id),
            None => entry.session_id.is_none(),
        }
    }

    pub async fn pending_targets(&self, group_id: &str, session_id: Option<&str>) -> Vec<String> {
        let mut targets: Vec<_> = self.tasks.read().await
            .values()
            .filter(|entry| Self::entry_in_scope(entry, group_id, session_id))
            .filter(|entry| matches!(entry.status, TaskLedgerStatus::Queued | TaskLedgerStatus::Dispatched))
            .map(target_name)
            .collect();
        targets.sort();
        targets
    }

    pub async fn pending_targets_at(
        &self,
        group_id: &str,
        session_id: Option<&str>,
        now_ms: u64,
    ) -> Vec<String> {
        self.ledger_summary_at(group_id, session_id, now_ms).await.pending
    }

    pub async fn has_pending(&self, group_id: &str, session_id: Option<&str>) -> bool {
        self.tasks.read().await
            .values()
            .any(|entry| {
                Self::entry_in_scope(entry, group_id, session_id)
                    && matches!(entry.status, TaskLedgerStatus::Queued | TaskLedgerStatus::Dispatched)
            })
    }

    pub async fn ledger_summary(&self, group_id: &str, session_id: Option<&str>) -> LedgerSummary {
        let mut summary = LedgerSummary::default();
        for entry in self.tasks.read().await.values() {
            if !Self::entry_in_scope(entry, group_id, session_id) {
                continue;
            }
            match entry.status {
                TaskLedgerStatus::Queued | TaskLedgerStatus::Dispatched => summary.pending.push(target_name(entry)),
                TaskLedgerStatus::Replied => summary.replied.push(target_name(entry)),
                TaskLedgerStatus::Failed => summary.failed.push(target_name(entry)),
                TaskLedgerStatus::Cancelled => summary.cancelled.push(target_name(entry)),
                TaskLedgerStatus::TimedOut => summary.timed_out.push(target_name(entry)),
            }
        }
        summary.pending.sort();
        summary.replied.sort();
        summary.failed.sort();
        summary.cancelled.sort();
        summary.timed_out.sort();
        summary
    }

    pub async fn ledger_summary_at(
        &self,
        group_id: &str,
        session_id: Option<&str>,
        now_ms: u64,
    ) -> LedgerSummary {
        let mut summary = LedgerSummary::default();
        for entry in self.tasks.read().await.values() {
            if !Self::entry_in_scope(entry, group_id, session_id) {
                continue;
            }
            match status_at(entry, now_ms) {
                TaskLedgerStatus::Queued | TaskLedgerStatus::Dispatched => summary.pending.push(target_name(entry)),
                TaskLedgerStatus::Replied => summary.replied.push(target_name(entry)),
                TaskLedgerStatus::Failed => summary.failed.push(target_name(entry)),
                TaskLedgerStatus::Cancelled => summary.cancelled.push(target_name(entry)),
                TaskLedgerStatus::TimedOut => summary.timed_out.push(target_name(entry)),
            }
        }
        summary.pending.sort();
        summary.replied.sort();
        summary.failed.sort();
        summary.cancelled.sort();
        summary.timed_out.sort();
        summary
    }

    pub async fn remove(&self, task_id: &str) -> Option<TaskEntry> {
        let mut aliases = self.aliases.write().await;
        aliases.retain(|_, value| value != task_id);
        drop(aliases);
        self.tasks.write().await.remove(task_id)
    }
}

impl TaskEntry {
    pub(crate) fn empty_tool_response_window(&self) -> bool {
        self.response_mode == ChatResponseMode::AfterLastToolCall
            && self.response_seen_tool_call && self.response_content.is_empty()
    }
}

pub fn new_task_entry(
    task_id: String,
    group_id: String,
    session_id: Option<String>,
    driver_bot: String,
    target_bot: String,
    target_bot_name: Option<String>,
    created_at_ms: u64,
    response_mode: ChatResponseMode,
) -> TaskEntry {
    TaskEntry {
        task_id,
        assignment_intent_id: None,
        summary: String::new(),
        group_id,
        session_id,
        driver_bot,
        target_bot,
        target_bot_name,
        created_at_ms,
        running_at_ms: None,
        last_activity_at_ms: None,
        terminal_at_ms: None,
        cancel_started: false,
        cancel_rejected: false,
        stopped_confirmed: false,
        cancel_reason: None,
        timeout_s: None,
        response_mode,
        status: TaskLedgerStatus::Dispatched,
        managed: false,
        managed_version: 0,
        managed_terminal_effects_done: false,
        response_content: String::new(),
        response_full_content: String::new(),
        response_strip_prefix: String::new(),
        response_seen_tool_call: false,
        terminal_result_delivered: false,
    }
}

fn target_name(entry: &TaskEntry) -> String {
    entry
        .target_bot_name
        .clone()
        .unwrap_or_else(|| entry.target_bot.clone())
}

fn status_at(entry: &TaskEntry, now_ms: u64) -> TaskLedgerStatus {
    let timeout_ms = entry.timeout_s.map(|seconds| seconds.saturating_mul(1000)).unwrap_or(TASK_TTL_MS);
    if !entry.managed && entry.status == TaskLedgerStatus::Dispatched
        && now_ms.saturating_sub(entry.created_at_ms) > timeout_ms
    {
        return TaskLedgerStatus::TimedOut;
    }
    entry.status
}

fn merge_snapshot_or_delta(current: &mut String, incoming: &str) {
    if incoming.starts_with(current.as_str()) {
        current.clear();
        current.push_str(incoming);
    } else {
        current.push_str(incoming);
    }
}

#[cfg(test)]
mod status_tests {
    use super::*;

    fn sample_entry(task_id: &str) -> TaskEntry {
        new_task_entry(
            task_id.to_string(),
            "g1".to_string(),
            None,
            "m1".to_string(),
            "w1".to_string(),
            Some("worker-1".to_string()),
            0,
            ChatResponseMode::AfterLastToolCall,
        )
    }

    #[tokio::test]
    async fn mark_replied_transitions_status() {
        let store = TaskStore::new();
        store.register(sample_entry("t1")).await;
        store.mark_replied("t1").await;
        assert_eq!(store.get("t1").await.unwrap().status, TaskLedgerStatus::Replied);
    }

    #[tokio::test]
    async fn pending_targets_lists_only_dispatched_in_session() {
        let store = TaskStore::new();
        let mut e1 = sample_entry("t1");
        e1.session_id = Some("s1".into());
        store.register(e1).await;
        let mut e2 = sample_entry("t2");
        e2.target_bot_name = Some("worker-2".into());
        e2.session_id = Some("s1".into());
        store.register(e2).await;
        let mut e3 = sample_entry("t3");
        e3.target_bot_name = Some("worker-3".into());
        e3.session_id = Some("s2".into());
        store.register(e3).await;
        store.mark_replied("t1").await;
        let pending = store.pending_targets("g1", Some("s1")).await;
        assert_eq!(pending, vec!["worker-2".to_string()]);
    }

    #[tokio::test]
    async fn mark_timed_out_removes_pending_and_updates_summary() {
        let store = TaskStore::new();
        let mut timed_out = sample_entry("t1");
        timed_out.session_id = Some("s1".into());
        store.register(timed_out).await;
        let mut still_pending = sample_entry("t2");
        still_pending.target_bot_name = Some("worker-2".into());
        still_pending.session_id = Some("s1".into());
        store.register(still_pending).await;
        let mut other_session = sample_entry("t3");
        other_session.target_bot_name = Some("worker-3".into());
        other_session.session_id = Some("s2".into());
        store.register(other_session).await;

        store.mark_timed_out("t1").await;

        assert_eq!(store.get("t1").await.unwrap().status, TaskLedgerStatus::TimedOut);
        assert!(store.has_pending("g1", Some("s1")).await);
        let pending = store.pending_targets("g1", Some("s1")).await;
        assert_eq!(pending, vec!["worker-2".to_string()]);
        let summary = store.ledger_summary("g1", Some("s1")).await;
        assert_eq!(summary.pending, vec!["worker-2".to_string()]);
        assert_eq!(summary.timed_out, vec!["worker-1".to_string()]);

        let other_summary = store.ledger_summary("g1", Some("s2")).await;
        assert_eq!(other_summary.pending, vec!["worker-3".to_string()]);
        assert!(other_summary.timed_out.is_empty());
    }

    #[tokio::test]
    async fn pending_past_ttl_reported_as_timed_out() {
        let store = TaskStore::new();
        let mut timed_out = sample_entry("t1");
        timed_out.session_id = Some("s1".into());
        timed_out.created_at_ms = 0;
        store.register(timed_out).await;

        let summary = store
            .ledger_summary_at("g1", Some("s1"), TASK_TTL_MS + 1)
            .await;
        assert!(summary.pending.is_empty());
        assert_eq!(summary.timed_out, vec!["worker-1".to_string()]);
        assert!(store
            .pending_targets_at("g1", Some("s1"), TASK_TTL_MS + 1)
            .await
            .is_empty());
    }

    #[tokio::test]
    async fn legacy_completion_guard_uses_each_tasks_custom_timeout() {
        for timeout_s in [60, 4 * 60 * 60] {
            let store = TaskStore::new();
            let mut entry = sample_entry("custom");
            entry.session_id = Some("s1".into());
            entry.timeout_s = Some(timeout_s);
            entry.created_at_ms = 1234;
            store.register(entry).await;
            let deadline = 1234 + timeout_s * 1000;
            let pending = store.pending_targets_at("g1", Some("s1"), deadline).await;
            assert_eq!(pending, vec!["worker-1".to_string()]);
            assert!(store.ledger_summary_at("g1", Some("s1"), deadline).await.timed_out.is_empty());
            assert!(store.pending_targets_at("g1", Some("s1"), deadline + 1).await.is_empty());
            assert_eq!(store.ledger_summary_at("g1", Some("s1"), deadline + 1).await.timed_out,
                vec!["worker-1".to_string()]);
        }
    }

    #[tokio::test]
    async fn none_session_scope_excludes_session_tasks() {
        let store = TaskStore::new();
        let mut group_only = sample_entry("t1");
        group_only.target_bot_name = Some("group-worker".into());
        store.register(group_only).await;
        let mut session_scoped = sample_entry("t2");
        session_scoped.target_bot_name = Some("session-worker".into());
        session_scoped.session_id = Some("s1".into());
        store.register(session_scoped).await;

        let pending = store.pending_targets("g1", None).await;
        assert_eq!(pending, vec!["group-worker".to_string()]);
        let summary = store.ledger_summary("g1", None).await;
        assert_eq!(summary.pending, vec!["group-worker".to_string()]);
    }

    #[tokio::test]
    async fn ledger_summary_groups_by_status_and_scope() {
        let store = TaskStore::new();
        let mut e1 = sample_entry("t1");
        e1.session_id = Some("s1".into());
        store.register(e1).await;
        let mut e2 = sample_entry("t2");
        e2.target_bot_name = Some("worker-2".into());
        e2.session_id = Some("s1".into());
        store.register(e2).await;
        store.mark_replied("t1").await;
        store.mark_failed("t2").await;

        let summary = store.ledger_summary("g1", Some("s1")).await;
        assert_eq!(summary.replied, vec!["worker-1".to_string()]);
        assert_eq!(summary.failed, vec!["worker-2".to_string()]);
        assert!(summary.pending.is_empty());
        assert!(summary.timed_out.is_empty());
    }
}
