//! A live Connector call must persist reports in order and finish only after the terminal hint.
#![allow(clippy::unwrap_used, reason = "test assertions")]
mod rig;
use bcs_dist_model::{AgentEventKind, TerminalStatus};
use rig::*;
use serde_json::json;

#[tokio::test(start_paused = true)]
async fn streamed_final_and_error_bypass_delta_coalescing_before_finish() {
    for (terminal, name) in [
        (final_event(), "final"),
        (event(AgentEventKind::Terminal { status: TerminalStatus::Failed }, json!({"state":"failed"})), "error"),
    ] {
        let rig = Rig::new().await;
        let events = rig.agent.start_stream();
        for text in ["first", "second", "third"] {
            events.send(delta(text)).unwrap();
        }
        events.send(terminal).unwrap();
        rig.worker.create().await;
        rig.worker.notify().await;
        let _running = rig.start();
        until("terminal admission and finish", || async {
            rig.phase().await == "ended"
        })
        .await;
        assert_eq!(rig.kinds().await, ["delta", "delta", "delta", name]);
        let calls = rig.store.calls();
        let positions = |op: &str, key: &str| {
            calls
                .iter()
                .enumerate()
                .filter(|(_, c)| c.starts_with(op) && c.contains(key))
                .map(|(i, _)| i)
                .collect::<Vec<_>>()
        };
        let rows = positions("stream.append", ":inbox:");
        let hints = positions("stream.append", ":wake");
        let finish = *positions("json.mutate", ":disp:").last().unwrap();
        assert_eq!(
            hints.len(),
            2,
            "one leading Delta and the terminal, not one wake per row"
        );
        assert!(rows[0] < hints[0] && hints[0] < rows[1]);
        assert!(rows[3] < hints[1] && hints[1] < finish);
    }
}

#[tokio::test(start_paused = true)]
async fn an_active_connector_does_not_reissue_a_leading_wake_after_store_cache_churn() {
    use bcs_dist_model::{AgentEvent, Did, HolderEpoch, InputSeq, Payload};
    use bcs_service_api::port::repo::distributed::inbox::AppendAgentEvent;
    let rig = Rig::new().await;
    let ports = rig.ports();
    let inbox = ports.inbox.clone();
    let engine = bcs_dist_connector::ConnectorEngine::new(rig.config.clone(), ports).unwrap();
    let events = rig.agent.start_stream();
    events.send(delta("first")).unwrap();
    rig.worker.create().await;
    rig.worker.notify().await;
    let running = tokio::spawn(async move { engine.run().await });
    let wakes = || {
        rig.store
            .calls()
            .iter()
            .filter(|c| c.starts_with("stream.append") && c.contains(":wake"))
            .count()
    };
    until("first wake", || async { wakes() == 1 }).await;
    let spec = dispatch_spec(&did());
    for n in 0..128 {
        inbox
            .append_stream(AppendAgentEvent {
                hop: Default::default(),
                sid: spec.sid.clone(),
                tid: spec.tid.clone(),
                event: AgentEvent {
                    retry_refused: false,
                    did: Did(format!("{}.other{n}", spec.tid.0)),
                    holder_epoch: HolderEpoch(1),
                    seq: InputSeq(1),
                    kind: AgentEventKind::ArtifactDelta,
                    remote_event_id: None,
                    payload: Payload::Inline(json!(n)),
                },
            })
            .await
            .unwrap();
    }
    let before = wakes();
    events.send(delta("second")).unwrap();
    events.send(final_event()).unwrap();
    until("finish", || async { rig.phase().await == "ended" }).await;
    assert_eq!(
        wakes() - before,
        1,
        "only Final bypasses this live call's trailing window"
    );
    running.abort();
}
