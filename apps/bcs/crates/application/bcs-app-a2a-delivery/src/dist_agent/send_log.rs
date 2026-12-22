//! The outbound send log an operator searches for, starting
//! from the dispatch's request id (`<did>:start`, `<did>:in:<seq>`).
//!
//! At most two events per send, never one per stream chunk:
//! - `A2A send started`, when the request is handed to the transport: the
//!   logical agent, request (message) id, presence of a context, the resolved
//!   binding, the RPC method actually used and a safe destination;
//! - `A2A send first result`, the first thing observed, with `elapsed_ms`
//!   measured from the outbound call (see `First`).
//!
//! A send that never reaches the transport (target unresolved, client not
//! buildable, request not expressible) logs `A2A send not attempted` instead,
//! still with the agent and request id. No event carries a message body, URL
//! path or query, header, credential, agent card or raw transport error.

use bcs_dist_model::{AgentId, RequestId};
use bcs_service_api::port::dist_agent::SendOutcome;
use std::time::Instant;

/// How a send reaches the agent, as far as it is safe to log.
#[derive(Clone, Debug)]
pub(super) struct Route {
    /// `HTTP+JSON`, `JSONRPC`, `GRPC`, or a custom binding's registered name
    /// (`CUSTOM` when no installed binding owns the URL).
    pub binding: String,
    /// `host[:port]` for the HTTP bindings, the mesh service for gRPC, or what
    /// a custom binding declares (`bcs_a2a_binding_api::Binding::destination`).
    pub destination: Option<String>,
}

/// The first observable result of a send.
///
/// Streaming: `first_event` (with the event's kind), `eof_before_first_event`
/// (the stream ended empty: the Connector saw nothing; whether the remote
/// handler received or ran the request stays unknown), `first_event_error`,
/// `timeout`, or `call_error` (opening the stream failed).
/// Unary: `task_reply`, `message_reply`, `call_error`, or `timeout`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum First {
    Event(&'static str),
    EofBeforeFirstEvent,
    FirstEventError,
    Timeout,
    TaskReply,
    MessageReply,
    CallError,
}

impl First {
    fn label(self) -> (&'static str, Option<&'static str>) {
        match self {
            First::Event(kind) => ("first_event", Some(kind)),
            First::EofBeforeFirstEvent => ("eof_before_first_event", None),
            First::FirstEventError => ("first_event_error", None),
            First::Timeout => ("timeout", None),
            First::TaskReply => ("task_reply", None),
            First::MessageReply => ("message_reply", None),
            First::CallError => ("call_error", None),
        }
    }
}

/// The outcome word and machine code of a send, as the Connector receives it.
fn outcome_of(outcome: &SendOutcome) -> (&'static str, Option<&str>) {
    match outcome {
        SendOutcome::Accepted { .. } => ("accepted", None),
        SendOutcome::Completed { .. } => ("completed", None),
        SendOutcome::Rejected { code } => ("rejected", Some(code)),
        SendOutcome::NotSent { code } => ("not_sent", Some(code)),
        SendOutcome::OutcomeUnknown { code } => ("outcome_unknown", Some(code)),
    }
}

/// A send that ended before anything was handed to the transport.
pub(super) fn not_attempted(agent: &AgentId, request_id: &RequestId, route: Option<&Route>, outcome: &SendOutcome) {
    let (outcome, code) = outcome_of(outcome);
    tracing::warn!(
        agent = %agent.0, request_id = %request_id.0,
        binding = route.map(|route| route.binding.as_str()),
        outcome, code, "A2A send not attempted"
    );
}

/// One send that was handed to the transport.
pub(super) struct SendLog<'a> {
    agent: &'a AgentId,
    request_id: &'a RequestId,
    method: &'static str,
    started: Instant,
}

impl<'a> SendLog<'a> {
    /// Logs the outbound call and starts its clock. `task_id` is the remote
    /// task a reply continues.
    pub fn started(
        agent: &'a AgentId,
        request_id: &'a RequestId,
        context_id: Option<&str>,
        task_id: Option<&str>,
        route: &Route,
        unary: bool,
    ) -> Self {
        let method = if unary { "SendMessage" } else { "SendStreamingMessage" };
        tracing::info!(
            agent = %agent.0, request_id = %request_id.0,
            context_present = context_id.is_some(), task_present = task_id.is_some(),
            binding = %route.binding, method, destination = route.destination.as_deref(),
            "A2A send started"
        );
        Self { agent, request_id, method, started: Instant::now() }
    }

    /// Logs the first observable result and the outcome handed back.
    pub fn first(&self, first: First, remote_task_id: Option<&str>, outcome: &SendOutcome) {
        let elapsed_ms = u64::try_from(self.started.elapsed().as_millis()).unwrap_or(u64::MAX);
        let (first, event) = first.label();
        let (outcome, code) = outcome_of(outcome);
        if code.is_none() {
            tracing::info!(
                agent = %self.agent.0, request_id = %self.request_id.0, method = self.method,
                first, event, remote_task_present = remote_task_id.is_some(), outcome, elapsed_ms, "A2A send first result"
            );
        } else {
            tracing::warn!(
                agent = %self.agent.0, request_id = %self.request_id.0, method = self.method,
                first, event, remote_task_present = remote_task_id.is_some(), outcome, code, elapsed_ms, "A2A send first result"
            );
        }
    }
}
