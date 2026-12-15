use bcs_dist_model::*;
use serde_json::json;

#[test]
fn hop_is_bounded_and_skew_is_measured_without_signed_overflow() -> Result<(), serde_json::Error> {
    let trace = "A9._:-".repeat(21) + "ab";
    let hop = HopMetadata::new(7, Some(trace.clone()));
    assert_eq!(hop.trace_id.as_ref(), Some(&trace));
    assert_eq!(hop.timing_at(10), HopTiming { queue_ms: 3, clock_skew_neg_ms: 0 });
    assert_eq!(hop.timing_at(4), HopTiming { queue_ms: 0, clock_skew_neg_ms: 3 });
    assert_eq!(HopMetadata::new(i64::MAX, None).timing_at(i64::MIN).clock_skew_neg_ms, u64::MAX);
    for invalid in ["", "a b", "a\n", "ü", &format!("{trace}x")] {
        let raw = json!({"enqueued_at_ms":7,"trace_id":invalid});
        assert_eq!(serde_json::from_value::<HopMetadata>(raw)?.trace_id, None);
        let forged = HopMetadata { enqueued_at_ms: 7, trace_id: Some(invalid.to_owned()) };
        assert_eq!(serde_json::to_value(forged)?["trace_id"], serde_json::Value::Null);
    }
    assert!(serde_json::from_value::<HopMetadata>(json!({"trace_id":"a"})).is_err());
    Ok(())
}

#[test]
fn session_limits_round_trip_without_a_runner_step_cap() -> Result<(), serde_json::Error> {
    let wire = json!({
        "max_queued_tasks": 32,
        "task_timeout_millis": 60_000,
        "max_inline_bytes": 65_536,
    });
    let limits: SessionLimits = serde_json::from_value(wire.clone())?;
    assert_eq!(serde_json::to_value(limits)?, wire);
    Ok(())
}

#[test]
fn admission_identity_has_no_physical_queue_offset() -> Result<(), serde_json::Error> {
    let wire = json!({"sid":"session-a","tid":"task-a","input_id":"input-a","business_digest":"content-a"});
    let receipt: AdmissionReceipt = serde_json::from_value(wire.clone())?;
    assert_eq!(serde_json::to_value(receipt)?, wire);
    Ok(())
}

#[test]
fn replay_position_preserves_backend_generation_and_scope() -> Result<(), serde_json::Error> {
    let wire = json!({"sid":"session-a","token":{"backend":"backend-a","generation":"log-v3","value":"example"}});
    let position: InboxPos = serde_json::from_value(wire.clone())?;
    assert_eq!(serde_json::to_value(&position)?, wire);
    let different_generation: InboxPos = serde_json::from_value(json!({
        "sid":"session-a","token":{"backend":"backend-a","generation":"log-v4","value":"example"}
    }))?;
    assert_ne!(position, different_generation);
    Ok(())
}

#[test]
fn event_indices_are_one_based_and_not_transport_timestamps() -> Result<(), serde_json::Error> {
    assert!(serde_json::from_value::<EventId>(json!({"commit":7,"index":0})).is_err());
    let event: EventId = serde_json::from_value(json!({"commit":7,"index":1}))?;
    assert_eq!(event.commit, CommitSeq(7));
    assert_eq!(event.index.get(), 1);
    Ok(())
}

#[test]
fn unknown_input_variants_do_not_silently_become_user_messages() {
    let input = json!({"schema_version":1,"sid":"s","tid":"t","input_id":"i",
        "business_digest":"d","body":{"kind":"future_variant","payload":null}});
    assert!(serde_json::from_value::<InputEnvelope>(input).is_err());
}

#[test]
fn accepted_cancellation_is_distinct_from_confirmed_cancellation() -> Result<(), serde_json::Error>
{
    let accepted: CancelObservation = serde_json::from_value(json!({"kind":"request_accepted"}))?;
    let confirmed: CancelObservation =
        serde_json::from_value(json!({"kind":"confirmed_canceled"}))?;
    let unknown: CancelObservation = serde_json::from_value(json!({"kind":"outcome_unknown"}))?;
    assert_ne!(accepted, confirmed);
    assert_ne!(unknown, confirmed);
    assert!(serde_json::from_value::<CancelObservation>(
        json!({"kind":"already_finished","outcome":"unknown"})
    )
    .is_err());
    Ok(())
}
