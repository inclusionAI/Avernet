//! @mention text rules shared by routing and bot-bound text projection.
//!
//! Only `@all` / `@所有人` and mentions of group members are routing
//! directives, wherever their `@` stands (`hello@bot`, `请@张三`, `@甲@乙`).
//! Every other `@` is ordinary text and keeps its `@` when the routed text
//! is projected for bots.
//!
//! A member id/name or `all` directly followed by `.` and a letter or digit
//! continues as an email or host domain (`ops@bot.example.com`) and is not
//! a mention.

use crate::group::Participant;

/// A group member that text may mention by id or display name.
#[derive(Debug, Clone, Copy)]
pub struct MentionCandidate<'a> {
    pub id: &'a str,
    pub name: Option<&'a str>,
}

impl<'a> From<&'a Participant> for MentionCandidate<'a> {
    fn from(participant: &'a Participant) -> Self {
        Self {
            id: &participant.bot_uuid,
            name: participant.bot_name.as_deref(),
        }
    }
}

/// What a recognized mention refers to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MentionTarget {
    /// Index into the candidate slice given to [`find_mentions`].
    Member(usize),
    /// `@all` / `@所有人`.
    All,
}

/// A recognized mention: `text[at]` is its `@`, `text[at + 1..end]` the
/// matched id, display name or `all` marker.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MentionMatch {
    pub at: usize,
    pub end: usize,
    pub target: MentionTarget,
}

/// Finds the `@all` markers and member mentions in `text`, in text order.
///
/// A member matches by display name followed by a display-name boundary or
/// the end of a word, or by id followed by the end of a word. When several
/// members match at one `@`, the longest id or name wins.
pub fn find_mentions(text: &str, candidates: &[MentionCandidate<'_>]) -> Vec<MentionMatch> {
    let mut found = Vec::new();
    let mut previous_end = 0;
    for (at, _) in text.match_indices('@') {
        if at < previous_end {
            continue;
        }
        let rest = &text[at + 1..];
        let member = member_match(rest, candidates);
        let target = match (all_marker_len(rest), member) {
            (Some(all_len), Some((_, member_len))) if all_len >= member_len => Some((all_len, MentionTarget::All)),
            (_, Some((index, member_len))) => Some((member_len, MentionTarget::Member(index))),
            (Some(all_len), None) => Some((all_len, MentionTarget::All)),
            (None, None) => None,
        };
        if let Some((len, target)) = target {
            previous_end = at + 1 + len;
            found.push(MentionMatch { at, end: previous_end, target });
        }
    }
    found
}

/// Whether `text` contains an `@all` / `@所有人` mention.
pub fn has_all_mention(text: &str, candidates: &[MentionCandidate<'_>]) -> bool {
    find_mentions(text, candidates)
        .iter()
        .any(|mention| mention.target == MentionTarget::All)
}

/// Removes the `@` of each given mention (`@张三` → `张三`) and keeps every
/// other character, including the `@` of email addresses. An `@` directly
/// after an ASCII letter or digit becomes a space, so `hello@bot` reads
/// `hello bot` rather than `hellobot`.
pub fn remove_mention_markers(text: &str, mentions: &[MentionMatch]) -> String {
    let mut cleaned = String::with_capacity(text.len());
    let mut copied = 0;
    for mention in mentions {
        cleaned.push_str(&text[copied..mention.at]);
        if text[..mention.at].chars().next_back().is_some_and(|previous| previous.is_ascii_alphanumeric()) {
            cleaned.push(' ');
        }
        copied = mention.at + 1;
    }
    cleaned.push_str(&text[copied..]);
    cleaned
}

/// [`find_mentions`] followed by [`remove_mention_markers`].
pub fn strip_mention_markers(text: &str, candidates: &[MentionCandidate<'_>]) -> String {
    remove_mention_markers(text, &find_mentions(text, candidates))
}

/// `.` followed by a letter or digit: the token continues as a domain.
fn continues_domain(remainder: &str) -> bool {
    remainder
        .strip_prefix('.')
        .and_then(|domain| domain.chars().next())
        .is_some_and(|next| next.is_ascii_alphanumeric())
}

fn all_marker_len(rest: &str) -> Option<usize> {
    if rest.starts_with("所有人") {
        return Some("所有人".len());
    }
    let marker = rest.get(..3).filter(|head| head.eq_ignore_ascii_case("all"))?;
    let remainder = &rest[marker.len()..];
    let continues_word = remainder
        .chars()
        .next()
        .is_some_and(|next| next.is_ascii_alphanumeric() || matches!(next, '_' | '-'));
    (!continues_word && !continues_domain(remainder)).then_some(marker.len())
}

fn member_match(rest: &str, candidates: &[MentionCandidate<'_>]) -> Option<(usize, usize)> {
    let mut best: Option<(usize, usize)> = None;
    for (index, candidate) in candidates.iter().enumerate() {
        let name_len = candidate
            .name
            .filter(|name| matches_at(rest, name, true))
            .map(str::len);
        let id_len = Some(candidate.id)
            .filter(|id| matches_at(rest, id, false))
            .map(str::len);
        if let Some(len) = name_len.max(id_len) {
            if best.is_none_or(|(_, best_len)| len > best_len) {
                best = Some((index, len));
            }
        }
    }
    best
}

fn matches_at(rest: &str, token: &str, display_name: bool) -> bool {
    if token.is_empty() || !rest.starts_with(token) {
        return false;
    }
    let remainder = &rest[token.len()..];
    !continues_domain(remainder)
        && (ends_word(remainder) || (display_name && is_display_name_boundary(remainder)))
}

/// The next character cannot continue an id-like word (`[-\w:]`).
fn ends_word(remainder: &str) -> bool {
    remainder
        .chars()
        .next()
        .is_none_or(|next| !(next.is_alphanumeric() || matches!(next, '-' | '_' | ':')))
}

fn is_unified_ideograph(ch: char) -> bool {
    matches!(
        ch,
        '\u{3400}'..='\u{4DBF}'
            | '\u{4E00}'..='\u{9FFF}'
            | '\u{F900}'..='\u{FAFF}'
            | '\u{20000}'..='\u{2FA1F}'
    )
}

fn is_display_name_boundary(remainder: &str) -> bool {
    let Some(next) = remainder.chars().next() else {
        return true;
    };
    next.is_whitespace()
        || matches!(
            next,
            ',' | '，'
                | '.'
                | '。'
                | '!'
                | '！'
                | '?'
                | '？'
                | ';'
                | '；'
                | '、'
                | '：'
                | '@'
                | '*'
                | '`'
                | '"'
                | '\''
                | ')'
                | '）'
                | ']'
                | '】'
                | '}'
                | '》'
        )
        || is_unified_ideograph(next)
}

#[cfg(test)]
mod tests {
    use super::*;

    const MEMBERS: [MentionCandidate<'static>; 3] = [
        MentionCandidate { id: "bot-a", name: Some("张三") },
        MentionCandidate { id: "bot-b", name: Some("QA Bot") },
        MentionCandidate { id: "ops", name: None },
    ];

    fn strip(text: &str) -> String {
        strip_mention_markers(text, &MEMBERS)
    }

    #[test]
    fn strips_member_mentions_by_name_and_id() {
        assert_eq!(strip("@张三 看下，@QA Bot 测试，@ops 部署"), "张三 看下，QA Bot 测试，ops 部署");
        assert_eq!(strip("请@张三看下"), "请张三看下");
        assert_eq!(strip("(@bot-a) @bot-b ok"), "(bot-a) bot-b ok");
    }

    #[test]
    fn keeps_email_addresses_and_non_member_at_text() {
        for text in [
            "发到 alice@example.com",
            "contact ops@corp.com",
            "mail ops@ops.example.com or x@bot-a.example.com",
            "@unknown hello",
            "@dataclass\nclass A: pass",
            "@opsx and @bot-ab",
            "user.name+tag@example.com",
        ] {
            assert_eq!(strip(text), text);
            assert!(find_mentions(text, &MEMBERS).is_empty(), "text: {text}");
        }
    }

    #[test]
    fn mention_directly_after_text_is_recognized() {
        assert_eq!(strip("hello@ops 你在干嘛"), "hello ops 你在干嘛");
        assert_eq!(strip("hello@张三 你在干嘛"), "hello 张三 你在干嘛");
        assert_eq!(strip("ping me@ops."), "ping me ops.");
        assert_eq!(strip("ask@QA Bot. Then ship"), "ask QA Bot. Then ship");
    }

    #[test]
    fn mixes_email_and_member_mention() {
        assert_eq!(
            strip("把 a@b.com 发给 @张三，抄送 c@d.com"),
            "把 a@b.com 发给 张三，抄送 c@d.com"
        );
    }

    #[test]
    fn chained_mentions_are_recognized() {
        let found = find_mentions("@ops@张三@bot-b hi", &MEMBERS);
        let targets: Vec<_> = found.iter().map(|m| m.target).collect();
        assert_eq!(
            targets,
            vec![MentionTarget::Member(2), MentionTarget::Member(0), MentionTarget::Member(1)]
        );
        assert_eq!(strip("@ops@张三@bot-b hi"), "ops 张三bot-b hi");
    }

    #[test]
    fn longest_member_match_wins() {
        let members = [
            MentionCandidate { id: "short", name: Some("张") },
            MentionCandidate { id: "long", name: Some("张三") },
        ];
        let found = find_mentions("@张三 好", &members);
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].target, MentionTarget::Member(1));
    }

    #[test]
    fn all_marker_requires_word_end() {
        for text in ["@all 看下", "@ALL: 看下", "请@所有人确认", "@all。", "hello@all 看下"] {
            assert!(has_all_mention(text, &MEMBERS), "text: {text}");
        }
        for text in ["hr@alliance.com", "x@all.example.com", "@allen 看下", "@all_hands"] {
            assert!(!has_all_mention(text, &MEMBERS), "text: {text}");
        }
        assert_eq!(strip("@all 看下 hr@alliance.com"), "all 看下 hr@alliance.com");
    }

    #[test]
    fn member_named_like_all_marker_prefix_is_a_member() {
        let members = [MentionCandidate { id: "allen", name: None }];
        let found = find_mentions("@allen hi", &members);
        assert_eq!(found[0].target, MentionTarget::Member(0));
    }
}
