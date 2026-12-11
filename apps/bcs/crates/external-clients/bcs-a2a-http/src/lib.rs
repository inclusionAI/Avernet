//! Outbound A2A adapter. HTTP+JSON and JSON-RPC protocol bindings are supplied
//! by the host via `dist_agent::http::HttpBindingFactory`.
pub mod grpc_client;
pub mod grpc_mesh;
#[cfg(feature = "dist-agent")]
mod binding_client;
/// Keeps "no connection was established" (= certainly not sent) in errors.
mod transport_error;
/// The distributed Connector's agent client (`DistAgentClientPort`); only with
/// the `dist-agent` feature, which adds the `bcs-dist-model` dependency.
#[cfg(feature = "dist-agent")]
pub mod dist_agent;
pub mod card;
pub mod card_fetch;
pub const DEDUP_EXTENSION: &str = "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/message-dedup/v1.md";
pub mod digest;
pub mod tools;
pub mod structured_exec;
