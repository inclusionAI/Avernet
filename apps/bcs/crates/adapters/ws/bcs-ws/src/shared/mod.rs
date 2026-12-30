pub mod connection_epoch;
pub mod connection_retirement;
pub mod output_permits;
pub mod protected_delivery;
pub mod run_channels;

pub use connection_retirement::SlowConnectionRetirement;
pub use output_permits::{OutputPermitStore, PermitInstallOutcome};
pub use protected_delivery::{DeliveryVisibility, OutboundFrame, RunClientSink, PROTECTED_FRAME_QUEUE_SIZE, TERMINAL_ENQUEUE_BUDGET};
pub use run_channels::RunChannelManager;
pub mod leadership_close;

/// True when the transport error is the peer dropping the TCP connection
/// without a WebSocket close handshake — the abrupt-disconnect signature of
/// a client page unload or network switch, not a server-side protocol
/// fault. Both WS handlers treat it as a normal client close instead of an
/// error.
pub(crate) fn is_connection_reset_without_closing_handshake(
    error: &impl std::fmt::Display,
) -> bool {
    error
        .to_string()
        .contains("Connection reset without closing handshake")
}
