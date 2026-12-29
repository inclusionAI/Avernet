//! Opt-in Singlebox companion: real Worker services, explicitly in-memory Store
//! mock, existing SQLite Result/Blob provider. No persistence/failover claim for
//! the Store mock; those cases run separately against the authorized PROXY.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "explicit test companion"
)]
mod assembly;
mod commands;
mod dispatch;
mod direct;
mod direct_connector_e2e;
mod gateway;
mod observers;
mod storage;
use bcs_dist_test_runner as workload;
use bcs_service_api::port::repo::distributed::budget::ScanBudgetPort;
use clap::Parser;
use std::{io::Write, path::PathBuf};
use tokio::io::{AsyncBufReadExt, BufReader};
#[derive(Parser)]
struct Args {
    #[arg(long)]
    archive: PathBuf,
    #[arg(long)]
    direct: bool,
    #[arg(long, conflicts_with = "direct")]
    wake_only: bool,
}
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = Args::parse();
    // stdout is reserved for the JSON-lines command protocol.
    tracing_subscriber::fmt()
        .with_env_filter("bcs_dist_worker::processor::diagnostics=info")
        .with_writer(std::io::stderr)
        .without_time()
        .json()
        .init();
    let host = assembly::Host::new(&args.archive, args.direct).await;
    if !args.wake_only {
        return serve(host).await;
    }
    let _scan_permits = (0..host.budget.profile().io_slots)
        .map(|_| host.budget.try_io().unwrap())
        .collect::<Vec<_>>();
    let processor = host.workers[0].processor.clone();
    let (stop, receiver) = tokio::sync::watch::channel(false);
    let commands = async {
        let result = serve(host).await;
        stop.send(true)?;
        result
    };
    tokio::try_join!(commands, async {
        processor.run(receiver).await.map_err(anyhow::Error::from)
    })?;
    Ok(())
}

async fn serve(mut host: assembly::Host) -> anyhow::Result<()> {
    let mut lines = BufReader::new(tokio::io::stdin()).lines();
    println!(
        "{}",
        serde_json::json!({"ready":true,"store":"memory_mock","archive":"sqlite","durable_store":false})
    );
    std::io::stdout().flush()?;
    while let Some(line) = lines.next_line().await? {
        if line.len() > 2 * 1024 * 1024 {
            anyhow::bail!("test command exceeds frame budget");
        }
        let request: serde_json::Value = serde_json::from_str(&line)?;
        if request["op"] == "quit" {
            break;
        }
        let reply = match host.command(request).await {
            Ok(value) => serde_json::json!({"ok":true,"value":value}),
            Err(error) => serde_json::json!({"ok":false,"error":error.to_string()}),
        };
        println!("{reply}");
        std::io::stdout().flush()?;
    }
    Ok(())
}
