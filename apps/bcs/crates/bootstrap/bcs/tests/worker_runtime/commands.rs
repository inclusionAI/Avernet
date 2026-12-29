//! JSON-lines driver; assertions live in the external process story.
use super::{assembly::Host, workload::*};
use bcs_dist_model::*;
use bcs_dist_store::inbox::{Clock, SystemClock};
use bcs_dist_worker::WorkerTaskAdmission;
use bcs_service_api::{
    core::dist_admission::{TaskAdmissionCommand, TaskAdmissionCoreService},
    port::{
        dist_agent::FrozenSessionProposal,
        dist_runtime::*,
        repo::distributed::{inbox::*, result::*, session::*, task_feed::*},
    },
};
use serde_json::{Value, json};
use std::{
    sync::{Arc, atomic::Ordering},
    time::Duration,
};
fn field<'a>(v: &'a Value, key: &str) -> anyhow::Result<&'a str> {
    v[key]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("missing string {key}"))
}
impl Host {
    pub async fn command(&mut self, request: Value) -> anyhow::Result<Value> {
        match field(&request, "op")? {
            "direct_protocol" => tokio::time::timeout(Duration::from_secs(10), super::direct::protocol(self, &request)).await?,
            "direct_listen" => Ok(json!(super::direct::listen(
                self, field(&request, "agent_url")?, field(&request, "registry_yaml")?,
            ).await?)),
            "direct_external_submit" => super::direct::submit_external(
                self, field(&request, "agent")?, field(&request, "context")?, field(&request, "text")?,
            ).await,
            "advance_connector_store_clock" => {
                let millis = request["millis"].as_i64().filter(|ms| *ms >= 0)
                    .ok_or_else(|| anyhow::anyhow!("expected nonnegative millis"))?;
                self.send_permit_clock.0.fetch_add(millis, Ordering::SeqCst);
                Ok(Value::Null)
            }
            "connector_pending" => {
                let engines = self.connectors.0.lock().unwrap().clone();
                let mut pending = 0;
                for engine in engines {
                    pending += engine.snapshot().await?.pending_effects;
                }
                Ok(json!(pending))
            }
            "drain_connector" => super::direct::drain_connector(self).await,
            "direct_connector_membership_loss_stage" => {
                super::direct_connector_e2e::membership_loss_stage(self, field(&request, "agent_url")?).await
            }
            "direct_connector_membership_loss_finish" => {
                super::direct_connector_e2e::membership_loss_finish(self).await
            }
            "direct_connector_large_batch_handoff_e2e" => {
                super::direct_connector_e2e::large_batch_handoff_e2e(self, field(&request, "agent_url")?).await
            }
            "gateway_listen" => Ok(json!(self.gateway_listen().await?)),
            "gateway_follow_stats" => {
                let stats = self.gateway_followers.take_stats();
                Ok(json!({
                    "active": stats.active, "rejected": stats.rejected, "empty": stats.empty,
                    "pages": stats.pages, "entries": stats.entries, "failures": stats.failures,
                    "cancelled": stats.cancelled, "gaps": stats.gaps,
                }))
            }
            "trace_gateway_reads" => {
                let key = self.layout.ev(&Sid(field(&request, "sid")?.into()))?;
                let start = request["start"].as_bool().unwrap_or(false);
                self.model.measure_io.store(start, Ordering::Relaxed);
                let trace = std::mem::take(&mut *self.model.store_operations.lock().unwrap());
                let suffix = format!("|r|stream.read|{key}");
                Ok(json!(trace.iter().filter(|row| row.ends_with(&suffix)).count()))
            }
            "admit" => {
                let sid = Sid(field(&request, "sid")?.into());
                let tid = Tid(field(&request, "tid")?.into());
                let spec = specification(sid.clone());
                let admission = WorkerTaskAdmission::new(
                    self.inbox.clone(),
                    Arc::new(|| SystemClock.now()),
                );
                let result = admission
                    .admit(&scope(), TaskAdmissionCommand {
                        received_at: None,
                        input: InputEnvelope {
                            hop: Default::default(),
                            schema_version: INBOX_SCHEMA_VERSION,
                            sid,
                            tid,
                            input_id: InputId(field(&request, "id")?.into()),
                            business_digest: Digest(String::new()),
                            body: InputBody::User {
                                payload: Payload::Inline(request["payload"].clone()),
                            },
                        },
                        create_session: Some(FrozenSessionProposal {
                            external_session: None,
                            target: spec.target,
                            mode_envelope: spec.mode_envelope,
                            authorized_agents: spec.authorized_agents,
                            limits: spec.limits,
                        }),
                        start_task: true,
                    })
                    .await?;
                Ok(json!(format!("{result:?}")))
            }
            "cancel" => {
                let result = self
                    .inbox
                    .admit(AdmitRequest {
                        scope: scope(),
                        input: InputEnvelope {
                            hop: Default::default(),
                            schema_version: INBOX_SCHEMA_VERSION,
                            sid: Sid(field(&request, "sid")?.into()),
                            tid: Tid(field(&request, "tid")?.into()),
                            input_id: InputId(field(&request, "id")?.into()),
                            business_digest: Digest(String::new()),
                            body: InputBody::Cancel { reason: None },
                        },
                        create_session: None,
                        create_task: None,
                    })
                    .await?;
                Ok(json!(format!("{result:?}")))
            }
            "task_activity" => {
                let tid = field(&request, "tid")?;
                let worker = self.workers.last().ok_or_else(|| anyhow::anyhow!("missing Worker"))?;
                let load = worker.runtime.local_load().ok_or_else(|| anyhow::anyhow!("missing local load"))?;
                let data = worker.processor.observations().await?;
                let task = data.tasks.iter().find(|t| t.tid.0 == tid);
                let families = self.model.key_deadlines().keys()
                    .map(|key| bcs_dist_store::layout::KeyLayout::key_family(key.as_bytes()))
                    .collect::<std::collections::BTreeSet<_>>();
                let activity = worker.activity.lock().unwrap();
                Ok(json!({
                    "started":activity.started, "finished":activity.finished,
                    "latest":activity.latest.get(tid), "recovery":activity.recovery.get(tid),
                    "resident":task.map(|t| t.phase), "age_ms":task.and_then(|t| t.age_ms),
                    "recovering_sessions":load.recovering, "key_families":families
                }))
            }
            "tick" => {
                let errors = self.tick(request["count"].as_u64().unwrap_or(1)).await?;
                Ok(
                    json!({"runner_calls":self.runner.calls.load(Ordering::SeqCst),"processor_errors":errors}),
                )
            }
            "snapshot" => Ok(serde_json::to_value(
                self.feed
                    .load_snapshot(&scope(), &Tid(field(&request, "tid")?.into()))
                    .await?,
            )?),
            "restore" => Ok(
                match self
                    .feed
                    .restore(&scope(), &Tid(field(&request, "tid")?.into()))
                    .await?
                {
                    Some(RestoredTask::Final(view)) => json!({"kind":"final","view":view}),
                    Some(RestoredTask::Live { view, cursor }) => {
                        json!({"kind":"live","view":view,"cursor":cursor})
                    }
                    None => Value::Null,
                },
            ),
            "archive" => Ok(serde_json::to_value(
                self.archive
                    .get_final(&scope(), &Tid(field(&request, "tid")?.into()))
                    .await?,
            )?),
            "trace_worker_session" => {
                let sid = Sid(field(&request, "sid")?.into());
                let start = request["start"].as_bool().unwrap_or(false);
                Ok(super::storage::trace_worker_session(
                    &self.model, &self.layout.ckpt(&sid)?, &self.layout.inbox(&sid)?, start,
                ))
            }
            "checkpoint" => Ok(serde_json::to_value(
                self.coordination
                    .load(&Sid(field(&request, "sid")?.into()))
                    .await?,
            )?),
            "handoff" => self.handoff_cycle().await,
            "add_worker" => {
                self.add_worker(field(&request, "name")?).await;
                Ok(json!(self.workers.len()))
            }
            "stop_worker" => {
                let worker = self
                    .workers
                    .get_mut(request["index"].as_u64().unwrap_or(0) as usize)
                    .ok_or_else(|| anyhow::anyhow!("worker missing"))?;
                worker.stopped = true;
                Ok(json!(true))
            }
            "advance_store_clock" => {
                self.model.advance(Duration::from_millis(
                    request["millis"].as_u64().unwrap_or(0).min(60_000),
                ));
                Ok(json!(true))
            }
            "lose_next_reply" => {
                self.model.lose_next_response();
                Ok(json!(true))
            }
            "dispatch" => self.dispatch_command(&request).await,
            "storage" => super::storage::command(self.model.as_ref(), &request).await,
            "inbox_explicit_retries" => super::storage::inbox_explicit_retries().await,
            "runtime" => {
                let w = self.workers.last().unwrap().runtime.snapshot().await?;
                Ok(
                    json!({"instance":w.instance,"ready":w.ready,"draining":w.draining,"active_work":w.active_work,"pending_effects":w.pending_effects}),
                )
            }
            "drain" => Ok(json!(format!(
                "{:?}",
                self.workers
                    .last()
                    .unwrap()
                    .runtime
                    .drain(Duration::from_millis(20))
                    .await?
            ))),
            other => anyhow::bail!("unknown command {other}"),
        }
    }
}
