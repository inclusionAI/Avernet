//! Bot public-group policy values and incremental admission helpers.
//!
//! A Bot's Owner independently controls whether the Bot may join public
//! Groups through the `bot_policy` permission profile. The stored policy is
//! JSON text so future keys survive a merge write.
//!
//! [`BotPolicyFact`] is only the boolean fact for a Bot that currently exists;
//! a missing policy produces no row. [`initial_usage`] seeds usage once from
//! the legacy visibility and never decides admission afterwards, so no
//! visibility field joins the eligibility types.
//!
//! [`BotPolicyRepoPort`](crate::port::repo::bot_policy::BotPolicyRepoPort)
//! `ensure` represents an authenticated GET and `save` an authenticated
//! PATCH. The `actor` on a [`PolicyChange`] is audit metadata only; the
//! repository does not decide Owner authority.
//!
//! Parsing reads the named boolean field directly from the raw text and lets
//! Serde reject duplicate keys (including escape-aliased duplicates) and
//! non-boolean values. It never parses into `serde_json::Value` first, because
//! that collapses duplicate keys. Only [`merge_policy`] converts to `Value`,
//! after validation, to preserve unknown future keys.

use crate::types::{ServiceError, ServiceResult};
use serde_json::Value;
use std::collections::BTreeSet;

/// Maximum number of Bot ids one policy read or write batch carries.
pub const POLICY_BATCH: usize = 100;
/// Permission profile name that carries the public-group usage policy.
pub const POLICY_NAME: &str = "bot_policy";
/// Stored JSON key for the public-group workflow usage permission.
pub const USAGE_KEY: &str = "allow_public_workflow_usage";

/// Boolean policy fact for one Bot that currently exists.
///
/// Bots without a policy row produce no fact at all.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BotPolicyFact {
    pub id: String,
    pub granted: bool,
}

/// One authenticated policy write. `actor` is recorded for audit only.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PolicyChange {
    pub id: String,
    pub actor: String,
    pub value: bool,
}

/// Outcome of an authenticated policy read or write.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PolicyWrite {
    /// The policy exists (after `ensure` seeded it) and carries this value.
    Saved(bool),
    /// The Bot has no policy row and `ensure` did not seed one.
    Missing,
    /// A concurrent write changed the row between read and save.
    Conflict,
}

/// Seeds public-group usage from the legacy visibility exactly once.
///
/// Only the exact `public` value seeds `true`; every other visibility seeds
/// `false`. The stored policy then decides admission on its own.
pub fn initial_usage(visibility: &str) -> bool {
    visibility == "public"
}

fn invalid_policy() -> ServiceError {
    ServiceError::InternalError("invalid bot_policy".into())
}

#[derive(serde::Deserialize)]
struct UsageFields {
    #[serde(default)]
    allow_public_workflow_usage: bool,
}

/// Reads the named boolean usage field from stored policy JSON.
///
/// `None` means no stored policy. An empty object uses the `false` default.
/// Non-object text, duplicate keys (including escape-aliased duplicates) and
/// non-boolean values are rejected.
pub fn policy_value(raw: Option<&str>) -> ServiceResult<Option<bool>> {
    let Some(raw) = raw else { return Ok(None) };
    if !raw.trim_start().starts_with('{') {
        return Err(invalid_policy());
    }
    let fields: UsageFields = serde_json::from_str(raw).map_err(|_| invalid_policy())?;
    Ok(Some(fields.allow_public_workflow_usage))
}

/// Merges the usage field into stored policy JSON.
///
/// Returns `None` when the stored value already matches and the key exists.
/// Unknown future keys are preserved because conversion to `Value` happens
/// only after [`policy_value`] validated the text.
pub fn merge_policy(raw: Option<&str>, value: bool) -> ServiceResult<Option<String>> {
    let previous = policy_value(raw)?;
    let mut doc: Value = serde_json::from_str(raw.unwrap_or("{}")).map_err(|_| invalid_policy())?;
    if previous == Some(value) && doc.get(USAGE_KEY).is_some() {
        return Ok(None);
    }
    doc[USAGE_KEY] = Value::Bool(value);
    Ok(Some(doc.to_string()))
}

/// Bot ids newly admitted when a Group becomes public.
///
/// Returns nothing when the Group is not public afterwards. Otherwise returns
/// the sorted set difference between `after` and `before`; an already-public
/// (or non-public) before-state never subtracts from the result.
pub fn admission_ids(
    before: Option<(bool, &[String])>,
    public_after: bool,
    after: &[String],
) -> Vec<String> {
    if !public_after {
        return vec![];
    }
    let mut ids: BTreeSet<_> = after.iter().cloned().collect();
    if let Some((true, old)) = before {
        for id in old {
            ids.remove(id);
        }
    }
    ids.into_iter().collect()
}

/// Ids that block a public-group admission because no granted fact exists.
pub fn blocking_ids(ids: &[String], facts: &[BotPolicyFact]) -> Vec<String> {
    let ok: BTreeSet<_> = facts.iter().filter(|b| b.granted).map(|b| &b.id).collect();
    ids.iter()
        .filter(|id| !ok.contains(*id))
        .cloned()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}
