//! Test-only executable: real BCS composition with a synthetic channel boundary.
mod agent_save_fixture;
mod provider;
mod cache_fixture;
mod network_tracing;
mod custom_binding;
mod request_headers;
#[path = "../a2a_http_identity/plugin.rs"]
mod app_identity;

#[derive(clap::Parser)]
struct Args {
    #[arg(short, long)]
    config_dir: Option<std::path::PathBuf>,
    #[arg(long)]
    print_config: bool,
    #[arg(long)]
    cache_fixture_port: Option<u16>,
    #[arg(long)]
    trace_output: Option<std::path::PathBuf>,
    #[arg(long)]
    a2a_peer_url: Option<String>,
    #[arg(long)]
    provider_request_headers: bool,
    #[arg(long, value_enum)]
    agent_save_fixture: Option<agent_save_fixture::MockAgentBeforeSaveHook>,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    use clap::Parser;
    let args = Args::parse();
    if args.print_config {
        println!("{}", serde_json::to_string(&bcs::BcsConfig::default())?);
        return Ok(());
    }
    if args.provider_request_headers { request_headers::install()?; }
    if let Some(url) = args.a2a_peer_url { custom_binding::install(url)?; }
    if let Some(port) = args.cache_fixture_port { cache_fixture::start(port).await?; }
    let recorder = args.trace_output.as_ref().map(|_| network_tracing::install()).transpose()?;
    let result = match args.agent_save_fixture {
        Some(hook) => {
            let extensions = bcs::BcsServerExtensions {
                agent_before_save_hook: Some(hook.factory()),
                ..Default::default()
            };
            app_identity::run_with_extensions(args.config_dir.as_ref(), extensions).await
        }
        None => app_identity::run(args.config_dir.as_ref()).await,
    };
    if let (Some(recorder), Some(path)) = (recorder, args.trace_output) { recorder.write(&path)?; }
    Ok(result?)
}
