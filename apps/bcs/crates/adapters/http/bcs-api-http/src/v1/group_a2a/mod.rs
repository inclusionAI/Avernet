//! V1 group A2A public surface (group A2A publication spec §4/§5).
//!
//! Mounts the anonymous Card read and the six standard operations under
//! ONE presence gate (the composition root's publication projection): the
//! routes stay independent of the management envelope (no principal
//! boundary, no invite gate), of the execution configuration, and of the
//! Direct JSON-RPC binding. Wire parameter extraction, the six handlers
//! and the single spec §5 error encoder live in the sibling modules.

mod accept;
pub(crate) mod card;
pub(crate) mod errors;
pub(crate) mod operations;
pub(crate) mod params;

use axum::Router;

use super::common::ApiState;

pub(crate) fn router() -> Router<ApiState> {
    Router::new()
        .route(
            "/api/v1/collaboration/a2a/groups/{group_id}/agent-card.json",
            axum::routing::get(card::get_group_agent_card),
        )
        .merge(operations::router())
}
