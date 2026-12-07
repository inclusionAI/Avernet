//! Central harness for the group A2A operation contracts (spec §5).
//!
//! Both conformance suites — the ordinary-host HTTP adapter tests
//! (`bcs-api-http`'s `group_a2a_http`) and the real-host bootstrap tests
//! (`bcs`'s `group_a2a_call_params`) — call THIS shared seam instead of
//! keeping local copies: the recording execution service for the
//! test-only seam substitution, and the exact spec §5 error-body and
//! wire-shape assertions.

use std::sync::{Arc, Mutex};

use bcs_service_api::application::group_a2a::{
    DeclaredCaller, GroupExecutionService, GroupOperation, GroupReply,
};
use bcs_group_a2a_card::{CALL_METADATA_EXTENSION_URI, GROUP_CALLER_EXTENSION_URI};
use bcs_service_api::application::dist_gateway::GatewayError;

/// The required group-caller extension U (the versioned parameter Schema
/// `$id`, also the Card declaration URI).
pub const GROUP_CALLER_URI: &str = GROUP_CALLER_EXTENSION_URI;
/// The optional public-progress extension P.
pub const PROGRESS_URI: &str = CALL_METADATA_EXTENSION_URI;
/// The single header carrier of list/get/subscribe.
pub const CALLER_PARAMS_HEADER: &str = "BCS-Group-Caller-Params";

/// One call captured by the recording seam.
#[derive(Debug, Clone, PartialEq)]
pub struct RecordedGroupCall {
    pub group: String,
    pub caller: DeclaredCaller,
    pub operation: GroupOperation,
}

impl RecordedGroupCall {
    /// The Send/Stream application inputs, if this call was one of them.
    #[allow(clippy::type_complexity)]
    pub fn send_inputs(
        &self,
    ) -> Option<(&str, Option<&str>, bool)> {
        match &self.operation {
            GroupOperation::Send(send) | GroupOperation::Stream(send) => {
                Some((send.message_id.as_str(), send.context_id.as_deref(), send.include_progress))
            }
            _ => None,
        }
    }
}

/// Test-only recording execution seam (spec §5 acceptance A6): captures
/// the group, the declared caller and the identity-free operation. The
/// production mount never sees this type.
#[derive(Default)]
pub struct RecordingGroupExecution {
    calls: Mutex<Vec<RecordedGroupCall>>,
    refusal: Option<GatewayError>,
}

impl RecordingGroupExecution {
    pub fn new() -> Arc<Self> {
        Arc::new(Self {
            calls: Mutex::new(Vec::new()),
            refusal: None,
        })
    }

    /// Answer every call with this refusal instead of the unconfigured
    /// condition.
    pub fn refusing(refusal: GatewayError) -> Arc<Self> {
        Arc::new(Self {
            calls: Mutex::new(Vec::new()),
            refusal: Some(refusal),
        })
    }

    pub fn take_calls(&self) -> Vec<RecordedGroupCall> {
        std::mem::take(&mut self.calls.lock().expect("recorder lock"))
    }
}

#[async_trait::async_trait]
impl GroupExecutionService for RecordingGroupExecution {
    async fn execute(
        &self,
        group: &str,
        who: &DeclaredCaller,
        operation: GroupOperation,
    ) -> Result<GroupReply, GatewayError> {
        self.calls.lock().expect("recorder lock").push(RecordedGroupCall {
            group: group.to_string(),
            caller: who.clone(),
            operation,
        });
        Err(self.refusal.clone().unwrap_or(GatewayError::Unavailable {
            code: "GROUP_EXECUTION_NOT_CONFIGURED".to_string(),
        }))
    }
}

/// Assert one spec §5/§11.6 error body line by line: the A2A `status` name,
/// `error.code` == the HTTP number, and a `google.rpc.ErrorInfo` detail
/// whose reason and domain match the matrix row.
pub fn assert_a2a_error_contract(
    http_status: u16,
    body: &serde_json::Value,
    expected_status: &str,
    expected_reason: &str,
    expected_domain: &str,
) {
    assert_eq!(
        body["error"]["code"].as_u64(),
        Some(u64::from(http_status)),
        "error.code equals the HTTP number for {expected_reason}"
    );
    assert_eq!(
        body["error"]["status"].as_str(),
        Some(expected_status),
        "canonical A2A status name for {expected_reason}"
    );
    assert!(
        body["error"]["message"].as_str().is_some_and(|message| !message.is_empty()),
        "{expected_reason} keeps a public message"
    );
    let details = body["error"]["details"]
        .as_array()
        .unwrap_or_else(|| panic!("details array for {expected_reason}"));
    let matching = details
        .iter()
        .filter(|detail| detail["@type"].as_str()
            == Some("type.googleapis.com/google.rpc.ErrorInfo"))
        .collect::<Vec<_>>();
    assert_eq!(matching.len(), 1, "exactly one ErrorInfo for {expected_reason}");
    assert_eq!(
        matching[0]["reason"].as_str(),
        Some(expected_reason),
        "the typed reason"
    );
    assert_eq!(
        matching[0]["domain"].as_str(),
        Some(expected_domain),
        "standard reasons live on a2a-protocol.org; BCS reasons on bcs.avernet.com"
    );
}

/// The response must carry the actually-activated URIs on
/// `A2A-Extensions` — both extensions in one request confirm both, a
/// caller-only request confirms U alone (spec §5). Callers pass the raw
/// header value (several `A2A-Extensions` lines are not expected on
/// responses).
pub fn assert_activated_extensions(actual: Option<&str>, expected: Option<&str>) {
    let (Some(actual), Some(expected)) = (actual, expected) else {
        assert_eq!(
            actual.is_some(),
            expected.is_some(),
            "A2A-Extensions echoed exactly when extensions activated"
        );
        return;
    };
    let mut activated_uris: Vec<&str> = actual.split(',').map(str::trim).collect();
    activated_uris.sort_unstable();
    let mut expected_uris: Vec<&str> = expected.split(',').map(str::trim).collect();
    expected_uris.sort_unstable();
    assert_eq!(activated_uris, expected_uris, "echoed activated extension URIs");
}
