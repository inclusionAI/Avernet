//! Display-name and ID @mention parsing for message routing.

use super::*;
use bcs_service_api::mention::{self, MentionCandidate, MentionTarget};

/// The @mentions of one routed message, parsed against session participants.
pub(super) struct ParsedMentions {
    /// `@all` / `@所有人` is present.
    pub(super) has_all: bool,
    /// Mentioned participants as bot_uuids, deduplicated in message order.
    pub(super) resolved: Vec<String>,
    /// The message with only the recognized mentions' `@` removed; email
    /// addresses and other `@` text stay verbatim.
    pub(super) cleaned_message: String,
}

pub(super) fn parse_mentions(session: &Group, message: &str) -> ParsedMentions {
    let candidates: Vec<_> = session
        .participants
        .iter()
        .map(MentionCandidate::from)
        .collect();
    let matches = mention::find_mentions(message, &candidates);
    let mut has_all = false;
    let mut resolved = Vec::new();
    for found in &matches {
        let MentionTarget::Member(index) = found.target else {
            has_all = true;
            continue;
        };
        let participant = &session.participants[index];
        if !resolved.contains(&participant.bot_uuid) {
            debug!(target: MSG_LOG_TARGET, mention = %&message[found.at + 1..found.end], resolved_to = %participant.bot_uuid, "routing mention match");
            resolved.push(participant.bot_uuid.clone());
        }
    }
    ParsedMentions {
        has_all,
        resolved,
        cleaned_message: mention::remove_mention_markers(message, &matches),
    }
}
