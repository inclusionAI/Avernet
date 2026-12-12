//! Outbound A2A adapter. SDK types stay at this delivery boundary.
pub mod client;
pub mod jsonrpc;
pub mod grpc_client;
pub mod grpc_mesh;
#[cfg(any(feature = "dist-agent", feature = "e2e-http"))]
mod binding_client;
/// Keeps "no connection was established" (= certainly not sent) in errors.
mod transport_error;
/// The distributed Connector's agent client (`DistAgentClientPort`); only with
/// the `dist-agent` feature, which adds the `bcs-dist-model` dependency.
#[cfg(feature = "dist-agent")]
pub mod dist_agent;
pub mod card;
pub mod card_fetch;
mod subscribe;
mod test_response;
pub mod digest;
mod client_json;
mod http_client;
pub use bcs_a2a_binding_api::{structured_exec, tools};

/// Explicit test host for loopback wire conformance and the instrumented Singlebox binary.
#[cfg(feature = "e2e-http")]
#[path = "../tests/support/reference_http.rs"]
pub mod reference_http;
