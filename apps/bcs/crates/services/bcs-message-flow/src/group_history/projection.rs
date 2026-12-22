//! Decode legacy Provider and group transcripts before public paging.
use std::collections::HashMap;
use bcs_service_api::{
    BCS_SYSTEM_MESSAGE, Group, GroupMessage, GroupMessageType, MessageRole, Participant,
};
use serde_json::Value;

const OPENCLAW_NO_REPLY_TOKEN: &str = "NO_REPLY";

pub(super) fn convert_bot_history_messages(
    group: &Group,
    session_participants: &[Participant],
    source_bot: &str,
    raw_messages: &[Value],
    requested_view_bot: Option<&str>,
    viewer_human_uuid: Option<&str>,
) -> (Vec<GroupMessage>, bool) {
    let participants: Vec<&Participant> = group
        .participants
        .iter()
        .chain(session_participants.iter())
        .collect();
    let name_to_uuid: HashMap<String, String> = participants
        .iter()
        .filter_map(|participant| {
            participant
                .bot_name
                .as_ref()
                .map(|name| (name.clone(), participant.bot_uuid.clone()))
        })
        .collect();
    let source_bot_name = participants
        .iter()
        .find(|participant| participant.bot_uuid == source_bot)
        .and_then(|participant| participant.bot_name.clone());

    let mut expanded_parts: Vec<(
        String,
        Option<String>,
        Option<String>,
        &Value,
        u64,
        String,
    )> = Vec::new();

    let mut filtered_notice = false;
    for message in raw_messages {
        let Some(role_str) = message.get("role").and_then(|r| r.as_str()) else {
            continue;
        };
        let raw_content = raw_message_content(message);
        let timestamp = message
            .get("timestamp")
            .and_then(|timestamp| timestamp.as_u64())
            .unwrap_or(0);

        let (parts, hidden) = public_parts(&raw_content);
        filtered_notice |= hidden;
        for (stripped_content, from_bot_name, from_bot_uuid) in parts {
            if role_str.eq_ignore_ascii_case("assistant")
                && is_openclaw_no_reply_history_content(&stripped_content)
            {
                continue;
            }
            expanded_parts.push((
                stripped_content,
                from_bot_name,
                from_bot_uuid,
                message,
                timestamp,
                role_str.to_string(),
            ));
        }
    }

    let messages = expanded_parts
        .into_iter()
        .map(|(stripped_content, from_bot_name, from_bot_uuid, message, timestamp, role_str)| {
            let is_system = from_bot_name.as_deref() == Some(BCS_SYSTEM_MESSAGE);

            let mut role = if is_system {
                MessageRole::System
            } else {
                match role_str.as_str() {
                    "assistant" => MessageRole::Assistant,
                    "tool_result" | "toolResult" => MessageRole::ToolResult,
                    _ => MessageRole::User,
                }
            };

            if !is_system && (from_bot_name.is_some() || from_bot_uuid.is_some()) {
                let is_self_message = from_bot_uuid
                    .as_ref()
                    .map(|uuid| uuid == source_bot)
                    .unwrap_or(false)
                    || from_bot_name
                    .as_ref()
                    .and_then(|name| name_to_uuid.get(name))
                    .map(|uuid| uuid == source_bot)
                    .unwrap_or(false);
                let from_uuid_resolved = from_bot_uuid.clone().or_else(|| {
                    from_bot_name
                        .as_ref()
                        .and_then(|name| name_to_uuid.get(name).cloned())
                });
                let is_viewer_message = requested_view_bot.map_or(false, |view_bot| {
                    from_uuid_resolved
                        .as_deref()
                        .map_or(false, |uuid| uuid == view_bot)
                });
                let is_viewer_human_message = viewer_human_uuid.map_or(false, |human_uuid| {
                    from_uuid_resolved
                        .as_deref()
                        .map_or(false, |uuid| uuid == human_uuid)
                });
                // Only promote to Assistant when the sender is a known bot
                // participant. Messages from non-bot entities (e.g. human
                // senders whose UUID appears in a [from:] prefix) keep their
                // original transcript role to avoid mis-ordering.
                let is_from_known_bot = from_uuid_resolved.as_ref().map_or(false, |uuid| {
                    participants.iter().any(|p| p.is_bot() && p.bot_uuid == *uuid)
                });
                if is_viewer_message || is_viewer_human_message {
                    role = MessageRole::User;
                } else if !is_self_message && is_from_known_bot {
                    role = MessageRole::Assistant;
                }
            }

            let (sender, bot_name) = if let Some(ref name) = from_bot_name {
                let uuid = from_bot_uuid
                    .clone()
                    .or_else(|| name_to_uuid.get(name).cloned())
                    .unwrap_or_else(|| "user".to_string());
                (uuid, from_bot_name.clone())
            } else if let Some(ref uuid) = from_bot_uuid {
                let name = participants
                    .iter()
                    .find(|participant| participant.bot_uuid == *uuid)
                    .and_then(|participant| participant.bot_name.clone());
                (uuid.clone(), name)
            } else {
                match role {
                    MessageRole::Assistant | MessageRole::ToolResult => {
                        (source_bot.to_string(), source_bot_name.clone())
                    }
                    MessageRole::User => ("user".to_string(), None),
                    MessageRole::System => ("system".to_string(), None),
                }
            };

            let metadata = history_metadata_for_message(role, message, &stripped_content);
            let id = message
                .get("id")
                .and_then(|id| id.as_str())
                .map(str::to_string)
                .unwrap_or_else(|| uuid::Uuid::new_v4().to_string());

            let message_type = if from_bot_name.as_deref() == Some(BCS_SYSTEM_MESSAGE) {
                GroupMessageType::System
            } else {
                GroupMessageType::Bot
            };

            GroupMessage {
                id,
                timestamp,
                sender,
                content: stripped_content,
                message_type,
                bot_name,
                role,
                run_id: String::new(),
                history_meta: message.get("historyMeta").cloned(),
                metadata,
                attachments: None,
            }
        })
        .collect();
    (messages, filtered_notice)
}

fn raw_message_content(message: &Value) -> String {
    message
        .get("content")
        .and_then(|content| content.as_str())
        .map(str::to_string)
        .or_else(|| {
            message.get("content")?.as_array().map(|blocks| {
                blocks
                    .iter()
                    .filter_map(|block| block.get("text")?.as_str())
                    .collect::<Vec<_>>()
                    .join("")
            })
        })
        .unwrap_or_default()
}

fn history_metadata_for_message(
    role: MessageRole,
    message: &Value,
    stripped_content: &str,
) -> Option<Value> {
    if role == MessageRole::ToolResult {
        let mut metadata = serde_json::Map::new();
        if let Some(value) = message.get("toolName") {
            metadata.insert("tool_name".to_string(), value.clone());
        }
        if let Some(value) = message.get("toolCallId") {
            metadata.insert("tool_call_id".to_string(), value.clone());
        }
        if let Some(value) = message.get("isError") {
            metadata.insert("is_error".to_string(), value.clone());
        }
        if !stripped_content.is_empty() {
            metadata.insert(
                "result".to_string(),
                Value::String(stripped_content.to_string()),
            );
        }
        return (!metadata.is_empty()).then_some(Value::Object(metadata));
    }

    if role == MessageRole::Assistant {
        let mut metadata = serde_json::Map::new();
        if message.get("stopReason").and_then(|value| value.as_str()) == Some("toolUse") {
            metadata.insert(
                "stop_reason".to_string(),
                Value::String("toolUse".to_string()),
            );
        }
        if let Some(blocks) = message
            .get("content")
            .and_then(|content| content.as_array())
        {
            let tool_calls: Vec<Value> = blocks
                .iter()
                .filter(|block| {
                    block.get("type").and_then(|value| value.as_str()) == Some("toolCall")
                })
                .map(|block| {
                    let mut tool_call = serde_json::Map::new();
                    if let Some(value) = block.get("name") {
                        tool_call.insert("tool_name".to_string(), value.clone());
                    }
                    if let Some(value) = block.get("id") {
                        tool_call.insert("tool_call_id".to_string(), value.clone());
                    }
                    if let Some(value) = block.get("arguments") {
                        tool_call.insert("arguments".to_string(), value.clone());
                    }
                    Value::Object(tool_call)
                })
                .collect();
            if !tool_calls.is_empty() {
                metadata.insert("tool_calls".to_string(), Value::Array(tool_calls));
            }
        }
        return (!metadata.is_empty()).then_some(Value::Object(metadata));
    }

    None
}

fn is_openclaw_no_reply_history_content(content: &str) -> bool {
    let trimmed = content.trim();
    if trimmed.eq_ignore_ascii_case(OPENCLAW_NO_REPLY_TOKEN) {
        return true;
    }
    if !trimmed.starts_with('{')
        || !trimmed.ends_with('}')
        || !trimmed.contains(OPENCLAW_NO_REPLY_TOKEN)
    {
        return false;
    }
    let Ok(parsed) = serde_json::from_str::<Value>(trimmed) else {
        return false;
    };
    let Some(object) = parsed.as_object() else {
        return false;
    };
    if object.len() != 1 {
        return false;
    }
    object
        .get("action")
        .and_then(|value| value.as_str())
        .map(|action| action.trim().eq_ignore_ascii_case(OPENCLAW_NO_REPLY_TOKEN))
        .unwrap_or(false)
}

pub(super) fn normalize_group_store_messages(
    participants: &[Participant],
    messages: Vec<GroupMessage>,
) -> Vec<GroupMessage> {
    let name_to_uuid: HashMap<String, String> = participants
        .iter()
        .filter_map(|p| p.bot_name.as_ref().map(|name| (name.clone(), p.bot_uuid.clone())))
        .collect();

    messages
        .into_iter()
        .flat_map(|message| {
            let parts = handle_queued_message(&message.content);
            if parts.is_empty() {
                return Vec::new();
            }
            let split = parts.len() > 1;
            parts
                .into_iter()
                .map(|(content, bot_name, bot_uuid)| {
                    let sender = bot_uuid
                        .clone()
                        .or_else(|| {
                            bot_name
                                .as_ref()
                                .and_then(|name| name_to_uuid.get(name).cloned())
                        })
                        .unwrap_or_else(|| message.sender.clone());
                    let id = if split {
                        uuid::Uuid::new_v4().to_string()
                    } else {
                        message.id.clone()
                    };
                    let message_type = if bot_name.as_deref() == Some(BCS_SYSTEM_MESSAGE) {
                        GroupMessageType::System
                    } else {
                        GroupMessageType::Bot
                    };

                    GroupMessage {
                        id,
                        timestamp: message.timestamp,
                        sender,
                        content,
                        message_type,
                        bot_name,
                        role: message.role,
                        run_id: String::new(),
                        history_meta: message.history_meta.clone(),
                        metadata: message.metadata.clone(),
                        attachments: None,
                    }
                })
                .collect::<Vec<_>>()
        })
        .collect()
}

fn strip_from_prefix(content: &str) -> (String, Option<String>, Option<String>) {
    let (content, header_name, header_uuid) = strip_bcs_context_header(content);
    if let Some(rest) = content.strip_prefix("[from:") {
        if let Some(end) = rest.find(']') {
            let bot_name = rest[..end].to_string();
            let body = rest[end + 1..].to_string();
            return (body, Some(bot_name), None);
        }
    }
    (content.to_string(), header_name, header_uuid)
}

fn strip_bcs_context_header(content: &str) -> (String, Option<String>, Option<String>) {
    let trimmed = content.trim_start();
    if !trimmed.starts_with("[BCS Context]")
        && !trimmed.starts_with("[BCS Group Context]")
        && !trimmed.starts_with("[BCS Message]")
    {
        return (content.to_string(), None, None);
    }

    let (sender_name, sender_uuid) = trimmed
        .lines()
        .find_map(|line| {
            let line = line.trim();
            let rest = line
                .strip_prefix("- 消息来自:")
                .or_else(|| line.strip_prefix("- 消息来自："))?;
            let sender = rest.trim();
            if sender.is_empty() || sender == "system" {
                return None;
            }
            if let Some(paren_pos) = sender.find(')') {
                let open_pos = sender[..paren_pos].rfind('(')?;
                if open_pos > 0 {
                    let name = sender[..open_pos].to_string();
                    let uuid = sender[open_pos + 1..paren_pos].to_string();
                    return Some((Some(name), Some(uuid)));
                }
            }
            Some((None, Some(sender.to_string())))
        })
        .unwrap_or((None, None));

    if let Some(marker_pos) = trimmed.find("[消息内容]") {
        let after_marker = &trimmed[marker_pos + "[消息内容]".len()..];
        let body = after_marker.strip_prefix('\n').unwrap_or(after_marker);
        return (body.to_string(), sender_name, sender_uuid);
    }
    if let Some(pos) = trimmed.find("\n\n") {
        return (trimmed[pos + 2..].to_string(), sender_name, sender_uuid);
    }
    (String::new(), sender_name, sender_uuid)
}

fn handle_queued_message(content: &str) -> Vec<(String, Option<String>, Option<String>)> {
    public_parts(content).0
}

fn public_parts(content: &str) -> (Vec<(String, Option<String>, Option<String>)>, bool) {
    let mut parts = split_queued_message(content);
    let total = parts.len();
    let from_machine = |name: Option<&str>, id: Option<&str>| {
        id == Some(bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER)
            || name == Some(bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER_NAME)
            || name == Some(bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER)
    };
    // Old Sessions can still read Provider transcripts. They carry the
    // envelope's sender and text instead of durable message_type/audience.
    // Filter each part independently, including a Send with bound history.
    parts.retain(|(text, name, id)| {
        let marker = "[State Machine Run Result]";
        if !text.contains(marker) { return true; }
        if from_machine(name.as_deref(), id.as_deref()) { return false; }
        if name.is_some() || id.is_some() { return true; }
        // A Provider can pad the envelope or prepend a bracketed timestamp.
        // Recheck only the leading envelope, never a quoted example in prose.
        let trimmed = text.trim_start();
        let envelope = trimmed.strip_prefix('[').and_then(|s| s.split_once(']'))
            .filter(|(prefix, _)| !prefix.starts_with("from:") && prefix.contains(':')
                && prefix.chars().any(|c| c.is_ascii_digit()))
            .map_or(trimmed, |(_, body)| body.trim_start());
        if envelope != text {
            let (_, sender, actor) = strip_from_prefix(envelope);
            if from_machine(sender.as_deref(), actor.as_deref()) { return false; }
        }
        // Queue-overflow summaries have no per-entry sender. A Provider can
        // also strip the envelope completely, leaving the notice as raw text.
        // Never return a partial summary containing private fields.
        !(text.starts_with("Dropped ") || text.starts_with("[Queue overflow]")
            || text.lines().any(|line| line.trim() == marker))
    });
    let hidden = parts.len() != total;
    (parts, hidden)
}

fn split_queued_message(content: &str) -> Vec<(String, Option<String>, Option<String>)> {
    let trimmed = content.trim_start();
    if !trimmed.starts_with("[Queued messages") {
        return vec![strip_from_prefix(content)];
    }

    let mut results = Vec::new();

    // Split by "\n---\nQueued #" to isolate individual queued messages.
    // The first chunk (before the first split) contains the header + optional dropped summary.
    let split_marker = "\n---\nQueued #";
    let split_point = content.find(split_marker);

    let (header_part, queued_rest) = match split_point {
        Some(pos) => {
            let after_marker = &content[pos + split_marker.len()..];
            (content[..pos].trim(), Some(format!("Queued #{}", after_marker)))
        }
        None => (content.trim(), None),
    };

    // --- Process header_part (drop [Queued messages...], extract dropped summary) ---
    let mut header_lines = header_part.lines().peekable();
    // Discard leading lines that start with "[Queued messages"
    while let Some(line) = header_lines.peek() {
        if line.trim_start().starts_with("[Queued messages") {
            header_lines.next();
        } else {
            break;
        }
    }

    let remaining_header: Vec<&str> = header_lines.collect();
    let remaining_str = remaining_header.join("\n").trim().to_string();

    if !remaining_str.is_empty() {
        // Check for [Queue overflow] Dropped N messages due to cap.
        let mut dropped_count: Option<usize> = None;
        let mut summary_start: Option<usize> = None;

        for (idx, line) in remaining_header.iter().enumerate() {
            let t = line.trim();
            if t.starts_with("[Queue overflow] Dropped ") {
                if let Some(start) = t.find("Dropped ") {
                    let after = &t[start + 8..];
                    if let Some(end) = after.find(" messages") {
                        if let Ok(n) = after[..end].parse::<usize>() {
                            dropped_count = Some(n);
                        }
                    }
                }
            }
            if t.eq_ignore_ascii_case("Summary:") {
                summary_start = Some(idx);
                break;
            }
        }

        if let Some(n) = dropped_count {
            let summary_lines: Vec<&str> = if let Some(start_idx) = summary_start {
                remaining_header.iter().skip(start_idx + 1).copied().collect()
            } else {
                // If no explicit "Summary:" line, take everything after the overflow line
                remaining_header.iter().skip_while(|l| !l.trim().starts_with("[Queue overflow]")).skip(1).copied().collect()
            };
            let dropped_body = summary_lines.join("\n");
            let content = if dropped_body.is_empty() {
                format!("Dropped {} messages:", n)
            } else {
                format!("Dropped {} messages:\n{}", n, dropped_body)
            };
            results.push((content, None, None));
        }
    }

    // --- Process queued_rest (each "Queued #N" block) ---
    if let Some(ref rest) = queued_rest {
        // Split rest by subsequent "\n---\nQueued #"
        let mut segments: Vec<&str> = rest.split("\n---\nQueued #").collect();
        if segments.is_empty() {
            segments.push(rest);
        }

        for segment in segments {
            let seg_trimmed = segment.trim_start();

            // Remove "Queued #N" prefix and trailing empty lines
            let body = if let Some(first_nl) = seg_trimmed.find('\n') {
                let after_queued_line = &seg_trimmed[first_nl..];
                // Strip 1-3 leading newlines (the empty lines after Queued #N)
                let mut body = after_queued_line;
                for _ in 0..3 {
                    if body.starts_with('\n') {
                        body = &body[1..];
                    } else {
                        break;
                    }
                }
                body
            } else {
                // No newline after Queued #N → empty segment
                ""
            };

            if body.is_empty() {
                continue;
            }

            results.push(strip_from_prefix(body));
        }
    }

    // Fallback: no Queued # markers found, but header content remains after stripping
    // [Queued messages...] prefix and no dropped summary was extracted.
    // Try splitting on bare \n---\n as a fallback delimiter.
    if queued_rest.is_none() && !remaining_str.is_empty() && results.is_empty() {
        if let Some(pos) = remaining_str.find("\n---\n") {
            let body = remaining_str[pos + 5..].trim_start();
            if !body.is_empty() {
                results.push(strip_from_prefix(body));
            }
        } else {
            results.push(strip_from_prefix(&remaining_str));
        }
    }

    results
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn private_run_result_is_excluded_from_legacy_provider_and_group_transcripts() {
        let private = "[from:BCS State Machine][State Machine Run Result]\n{\"run_id\":\"hidden\"}";
        let context = format!("[BCS Context]\n\n[消息内容]\n{private}");
        let bound = "[from:BCS State Machine]history\n当前请求：\n[State Machine Run Result]\n{}";
        let raw = "[State Machine Run Result]\n{\"run_id\":\"hidden\"}";
        let overflow = format!("[Queued messages while agent was busy]\n\n[Queue overflow] Dropped 1 messages due to cap.\nSummary:\n- {private}");
        for content in [private, &context, bound, raw, &overflow] {
            assert!(handle_queued_message(content).is_empty());
        }
        let ordinary = "[from:BotA][State Machine Run Result]\n{}";
        assert_eq!(handle_queued_message("What does [State Machine Run Result] mean?").len(), 1);
        let bundled = format!("{overflow}\n---\nQueued #1\n\n\n{private}\n---\nQueued #2\n\n\n{ordinary}");
        let retained = handle_queued_message(&bundled);
        assert_eq!(retained.len(), 1);
        assert_eq!(retained[0].1.as_deref(), Some("BotA"));
        assert!(!retained[0].0.contains("hidden"));
    }

    #[test]
    fn private_run_result_stays_hidden_with_provider_padding_or_timestamp() {
        let notice = "[from:BCS State Machine][State Machine Run Result]\n{\"run_id\":\"hidden\"}";
        let wrapped = format!(
            "[Tue 09:00] [BCS Group Context]\n- 消息来自: BCS State Machine(bcs_state_machine)\n\n[消息内容]\n{notice}"
        );
        for content in [
            format!("  {notice}"),
            format!("[Tue 09:00] {notice}"),
            wrapped,
            "  [from:bcs_state_machine]  [State Machine Run Result]\ntruncated".into(),
            "[Tue 09:00] [from:BCS State Machine]history\n当前请求：\n[State Machine Run Result]\n{}".into(),
            "[State Machine Run Result]\ntruncated".into(),
        ] {
            let (visible, hidden) = public_parts(&content);
            assert!(hidden && visible.is_empty());
        }
        for content in [
            format!("[from:BotA]{notice}"),
            format!("Example:\n{notice}"),
            format!("  [from:BotA]{notice}"),
            format!("[Tue 09:00] [from:BotA]{notice}"),
        ] {
            let (visible, hidden) = public_parts(&content);
            assert!(!hidden && visible.len() == 1);
        }
    }

    #[test]
    fn test_handle_queued_message_standard_bundle_with_dropped() {
        let input = r#"[Queued messages while agent was busy]

[Queue overflow] Dropped 2 messages due to cap.
Summary:
- [from:国际DataBot]我是 **国际DataBot** ...
- [from:互联互通平台bot]哈哈，好嘞！...

---
Queued #1


[from:能力生产]哈哈，好的！...

---
Queued #2


[from:少灵个人助理（隐私）]热烈围观中...

---
Queued #3


[from:需求助手]哈哈，来了！..."#;

        let result = handle_queued_message(input);
        assert_eq!(result.len(), 4, "expected 1 dropped + 3 queued = 4");

        // Dropped summary (index 0)
        assert_eq!(
            result[0].0,
            "Dropped 2 messages:\n- [from:国际DataBot]我是 **国际DataBot** ...\n- [from:互联互通平台bot]哈哈，好嘞！..."
        );
        assert_eq!(result[0].1, None);
        assert_eq!(result[0].2, None);

        // Queued #1
        assert_eq!(result[1].0, "哈哈，好的！...\n");
        assert_eq!(result[1].1.as_deref(), Some("能力生产"));
        assert_eq!(result[1].2, None);

        // Queued #2
        assert_eq!(result[2].0, "热烈围观中...\n");
        assert_eq!(result[2].1.as_deref(), Some("少灵个人助理（隐私）"));

        // Queued #3
        assert_eq!(result[3].0, "哈哈，来了！...");
        assert_eq!(result[3].1.as_deref(), Some("需求助手"));
    }

    #[test]
    fn test_handle_queued_message_no_dropped() {
        let input = r#"[Queued messages while agent was busy]

---
Queued #1


[from:BotA]Hello

---
Queued #2


[from:BotB]World"#;

        let result = handle_queued_message(input);
        assert_eq!(result.len(), 2);
        assert_eq!(result[0].0, "Hello\n");
        assert_eq!(result[0].1.as_deref(), Some("BotA"));
        assert_eq!(result[1].0, "World");
        assert_eq!(result[1].1.as_deref(), Some("BotB"));
    }

    #[test]
    fn test_handle_queued_message_empty_queue() {
        let input = "[Queued messages while agent was busy]\n";
        let result = handle_queued_message(input);
        assert!(result.is_empty());
    }

    #[test]
    fn test_handle_queued_message_not_queue() {
        let input = "Normal message content";
        let result = handle_queued_message(input);
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].0, "Normal message content");
        assert_eq!(result[0].1, None);
        assert_eq!(result[0].2, None);
    }

    #[test]
    fn test_handle_queued_message_not_queue_with_from_prefix() {
        let input = "[from:BotA]Hello world";
        let result = handle_queued_message(input);
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].0, "Hello world");
        assert_eq!(result[0].1.as_deref(), Some("BotA"));
    }

    #[test]
    fn test_handle_queued_message_queued_with_double_newline_only() {
        let input = "[Queued messages while agent was busy]\n\n---\nQueued #1\n\n[from:BotA]hi\n";
        let result = handle_queued_message(input);
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].0, "hi\n");
        assert_eq!(result[0].1.as_deref(), Some("BotA"));
    }

    #[test]
    fn test_handle_queued_message_last_segment_no_trailing_newline() {
        let input = "[Queued messages while agent was busy]\n\n---\nQueued #1\n\n\n[from:BotA]bye";
        let result = handle_queued_message(input);
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].0, "bye");
        assert_eq!(result[0].1.as_deref(), Some("BotA"));
    }

    #[test]
    fn test_handle_queued_message_segment_without_queued_marker_falls_back() {
        // Bot message contains --- but no Queued # marker
        let input = "[Queued messages while agent was busy]\n\nSome description\n---\nNot a queued message\n";
        let result = handle_queued_message(input);
        // Header is dropped; the remaining part is treated as one fallback segment
        assert_eq!(result.len(), 1);
        assert_eq!(result[0].0, "Not a queued message");
        assert_eq!(result[0].1, None);
    }
}
