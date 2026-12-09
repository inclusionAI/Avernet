use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
};

use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Phase {
    Draining,
    Active,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CellOverride {
    pub from: String,
    pub to: String,
    pub phase: Phase,
    #[serde(default = "default_draining_secs")]
    pub draining_secs: u32,
}

fn default_draining_secs() -> u32 {
    6
}

/// An explicit operator assertion backed by the external operations procedure.
/// The configuration service trusts this assertion and cannot measure storage replication.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Confirmation {
    Planned,
    SourceIsolated,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RoutingUpdate {
    pub expected_revision: u64,
    pub overrides: BTreeMap<String, CellOverride>,
    #[serde(default)]
    pub confirmations: BTreeMap<String, Confirmation>,
    /// Optional lower bounds on the write generation for activations in this update.
    #[serde(default)]
    pub min_gen: BTreeMap<String, u64>,
}

/// Stable permission for one Cell ownership period, independent of unrelated revisions.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CellGrant {
    pub owner: String,
    pub revision: u64,
    pub min_gen: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RoutingState {
    pub revision: u64,
    pub overrides: BTreeMap<String, CellOverride>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub grants: BTreeMap<String, CellGrant>,
    pub updated_at: i64,
    pub updated_by: String,
}

impl RoutingState {
    pub fn initial() -> Self {
        Self {
            revision: 0,
            overrides: BTreeMap::new(),
            grants: BTreeMap::new(),
            updated_at: 0,
            updated_by: "bootstrap".into(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct RoutingPolicy {
    sites: BTreeSet<String>,
}

pub fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 32
        && name
            .bytes()
            .all(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit() || ch == b'-')
}

impl RoutingPolicy {
    pub fn new<'a>(sites: impl IntoIterator<Item = &'a str>) -> Result<Self> {
        let mut names = BTreeSet::new();
        for site in sites {
            ensure!(
                valid_name(site) && names.insert(site.to_owned()),
                "invalid or duplicate routing site"
            );
        }
        ensure!(!names.is_empty(), "at least one routing site is required");
        Ok(Self { sites: names })
    }

    pub fn sites(&self) -> &BTreeSet<String> {
        &self.sites
    }

    fn default_owner(&self, cell: &str) -> Option<&str> {
        self.sites.get(cell).map(String::as_str)
    }

    fn current_owner<'a>(&'a self, state: &'a RoutingState, cell: &str) -> Option<&'a str> {
        let home = self.default_owner(cell)?;
        Some(
            state
                .overrides
                .get(cell)
                .map_or(home, |change| match change.phase {
                    Phase::Draining => change.from.as_str(),
                    Phase::Active => change.to.as_str(),
                }),
        )
    }

    pub fn target<'a>(&'a self, state: &'a RoutingState, cell: &str) -> Option<&'a str> {
        let default = self.default_owner(cell)?;
        Some(
            state
                .overrides
                .get(cell)
                .map_or(default, |change| change.to.as_str()),
        )
    }

    pub fn can_write(&self, state: &RoutingState, cell: &str, zone: &str) -> bool {
        self.target(state, cell) == Some(zone)
            && state
                .overrides
                .get(cell)
                .is_none_or(|change| change.phase == Phase::Active)
    }

    pub(crate) fn retained_grant<'a>(
        &self,
        state: &'a RoutingState,
        cell: &str,
    ) -> Option<Cow<'a, CellGrant>> {
        if let Some(grant) = state.grants.get(cell) {
            return Some(Cow::Borrowed(grant));
        }
        let owner = self.current_owner(state, cell)?;
        // Routes established before generation tracking retain generation one.
        // Only a confirmed activation creates a new grant.
        Some(Cow::Owned(CellGrant {
            owner: owner.to_owned(),
            revision: 0,
            min_gen: 1,
        }))
    }

    pub(crate) fn writable_cells(&self, state: &RoutingState, zone: &str) -> BTreeSet<String> {
        self.sites
            .iter()
            .map(String::as_str)
            .filter(|cell| self.can_write(state, cell, zone))
            .map(str::to_owned)
            .collect()
    }

    pub fn validate(&self, state: &RoutingState) -> Result<()> {
        self.validate_overrides(state)?;
        ensure!(
            state.revision > 0 || state.overrides.is_empty(),
            "bootstrap routing cannot override a cell"
        );
        for (cell, grant) in &state.grants {
            ensure!(
                self.current_owner(state, cell) == Some(grant.owner.as_str())
                    && grant.revision <= state.revision
                    && ((grant.revision == 0 && grant.min_gen == 1)
                        || (grant.revision > 0 && grant.min_gen >= 2)),
                "invalid or mismatched cell grant"
            );
        }
        Ok(())
    }

    fn validate_overrides(&self, state: &RoutingState) -> Result<()> {
        for (cell, change) in &state.overrides {
            ensure!(
                self.default_owner(cell).is_some()
                    && self.sites.contains(&change.from)
                    && self.sites.contains(&change.to)
                    && change.from != change.to,
                "invalid cell, source, or destination"
            );
            ensure!(
                change.draining_secs <= 60,
                "draining_secs must be in 0..=60"
            );
            ensure!(
                state
                    .overrides
                    .get(&change.to)
                    .is_none_or(|target| target.to == change.to),
                "routing chains and cycles are forbidden"
            );
        }
        Ok(())
    }

    pub fn apply(
        &self,
        current: &RoutingState,
        update: &RoutingUpdate,
        now_ms: i64,
        operator: &str,
    ) -> Result<RoutingState> {
        self.validate(current)?;
        ensure!(
            update.expected_revision == current.revision,
            "revision conflict"
        );
        let mut next = RoutingState {
            revision: current
                .revision
                .checked_add(1)
                .ok_or_else(|| anyhow::anyhow!("revision exhausted"))?,
            overrides: update.overrides.clone(),
            grants: current.grants.clone(),
            updated_at: now_ms,
            updated_by: operator.to_owned(),
        };
        self.validate_overrides(&next)?;
        for (cell, prior) in &current.overrides {
            if !next.overrides.contains_key(cell) {
                ensure!(
                    prior.phase == Phase::Active
                        && Some(prior.to.as_str()) == self.default_owner(cell),
                    "only completed returns to the home zone may clear an override"
                );
            }
        }
        let mut used_confirmations = BTreeSet::new();
        for (cell, change) in &next.overrides {
            let prior = current.overrides.get(cell);
            if prior == Some(change) {
                continue;
            }
            ensure!(
                self.current_owner(current, cell) == Some(change.from.as_str()),
                "source must match current ownership"
            );
            let confirmation = update.confirmations.get(cell);
            match (change.phase, confirmation) {
                (Phase::Draining, None) => {
                    ensure!(
                        prior.is_none_or(|prior| prior.phase != Phase::Draining),
                        "complete the current drain before changing its destination"
                    );
                }
                (Phase::Active, Some(Confirmation::Planned)) => {
                    ensure!(
                        prior.is_some_and(|prior| {
                            prior.phase == Phase::Draining
                                && prior.to == change.to
                                && prior.draining_secs == change.draining_secs
                        }),
                        "planned activation requires a matching drain"
                    );
                    ensure!(
                        now_ms.saturating_sub(current.updated_at)
                            >= i64::from(change.draining_secs) * 1_000,
                        "configured drain observation time has not elapsed"
                    );
                    used_confirmations.insert(cell);
                }
                (Phase::Active, Some(Confirmation::SourceIsolated)) => {
                    ensure!(
                        change.draining_secs == 0,
                        "isolated source activation requires zero drain delay"
                    );
                    used_confirmations.insert(cell);
                }
                _ => anyhow::bail!("phase and confirmation disagree"),
            }
        }
        ensure!(
            used_confirmations.len() == update.confirmations.len(),
            "unused activation confirmation"
        );
        ensure!(
            update
                .min_gen
                .iter()
                .all(|(cell, value)| *value > 0 && used_confirmations.contains(cell)),
            "generation floors require activation and must be positive"
        );
        for cell in used_confirmations {
            let prior = self
                .retained_grant(current, cell)
                .ok_or_else(|| anyhow::anyhow!("activation has no prior grant"))?;
            let min_gen = prior
                .min_gen
                .checked_add(1)
                .ok_or_else(|| anyhow::anyhow!("write generation exhausted"))?
                .max(update.min_gen.get(cell).copied().unwrap_or(1));
            next.grants.insert(
                cell.clone(),
                CellGrant {
                    owner: next.overrides[cell].to.clone(),
                    revision: next.revision,
                    min_gen,
                },
            );
        }
        self.validate(&next)?;
        Ok(next)
    }
}
