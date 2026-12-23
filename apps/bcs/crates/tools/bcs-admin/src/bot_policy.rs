//! `bot-policy` maintenance commands (Task 4).
//!
//! `bot-policy backfill` scans live entity Bots in the process environment,
//! validates existing policy text and inserts only the missing `bot_policy`
//! profiles. Dry-run is the default; writes require both `--apply` and
//! `--maintenance` (the write-stop window). The command owns no SQL: it drives
//! [`DbBotPolicyStore::backfill_page`] and prints only the environment, cursor
//! and counts (never Bot identities or raw policy text).

use std::path::PathBuf;

use anyhow::{bail, Result};
use bcs_edge_permission_store::DbBotPolicyStore;
use clap::Subcommand;

use crate::bot_authority::{BotAuthorityEnvArgs, GovernanceDb, open_governance_db};

#[derive(Debug, Subcommand)]
pub enum BotPolicyCommand {
    /// Insert missing `bot_policy` profiles for live entity Bots.
    /// Dry-run unless `--apply --maintenance` is given.
    Backfill {
        /// Write the missing rows. Requires `--maintenance`.
        #[arg(long)]
        apply: bool,
        /// Confirm the maintenance window: the legacy/template writers were
        /// frozen before this command runs.
        #[arg(long)]
        maintenance: bool,
        /// SQLite database file (overrides the configured
        /// `[database.sqlite].path`).
        #[arg(long)]
        sqlite_path: Option<PathBuf>,
    },
}

pub(crate) async fn run_bot_policy(
    args: &BotPolicyCommand,
    env_args: &BotAuthorityEnvArgs,
) -> Result<()> {
    let BotPolicyCommand::Backfill {
        apply,
        maintenance,
        sqlite_path,
    } = args;
    if *apply && !*maintenance {
        bail!(
            "--maintenance is required: freeze the legacy and template \
             writers inside the maintenance window first; run without \
             --apply as the dry-run"
        );
    }
    let env_args = BotAuthorityEnvArgs {
        sqlite_path: sqlite_path.clone(),
        ..env_args.clone()
    };
    let db = open_governance_db(&env_args).await?;
    let report = backfill(&db, *apply).await?;
    print!("{report}");
    Ok(())
}

/// Paged backfill over the store, one environment at a time.
///
/// A page containing an invalid record makes no writes; the command reports it
/// and stops. Apply pages insert only missing rows and verify the batch inside
/// the same transaction; any failure rolls the page back and stops.
pub(crate) async fn backfill(db: &GovernanceDb, apply: bool) -> Result<String> {
    let env = bcs_config::resolve_env_str();
    let store = DbBotPolicyStore::new(db.plugin(), db.flavor(), env.clone());
    let mut output = format!(
        "bot-policy backfill ({}, env={env})\n",
        if apply {
            "apply"
        } else {
            "dry-run, ZERO writes"
        }
    );
    let mut after = 0_u64;
    let mut total_missing = 0usize;
    let mut total_inserted = 0usize;
    let mut total_invalid = 0usize;
    loop {
        let page = store.backfill_page(after, apply).await?;
        total_missing += page.missing;
        total_inserted += page.inserted;
        total_invalid += page.invalid;
        output.push_str(&format!(
            "cursor={after} scanned={} missing={} inserted={} invalid={}\n",
            page.scanned, page.missing, page.inserted, page.invalid
        ));
        if page.invalid > 0 {
            bail!(
                "page at cursor {after} contains {} invalid bot_policy record(s); \
                 no writes were made for that page and the backfill stopped",
                page.invalid
            );
        }
        let Some(next) = page.next_id else { break };
        if next <= after {
            bail!("invalid backfill cursor: {next} does not advance past {after}");
        }
        after = next;
    }
    output.push_str(&format!(
        "summary: missing={total_missing} inserted={total_inserted} invalid={total_invalid}\n"
    ));
    if apply {
        output.push_str(
            "result: apply complete; rerun as a dry-run and require \
             missing=0 invalid=0 before switching traffic\n",
        );
    } else if total_missing > 0 || total_invalid > 0 {
        output.push_str(
            "result: incomplete; resolve the counts above before switching traffic\n",
        );
    } else {
        output.push_str("result: complete; missing=0 invalid=0\n");
    }
    Ok(output)
}

#[cfg(test)]
#[path = "bot_policy_tests.rs"]
mod tests;
