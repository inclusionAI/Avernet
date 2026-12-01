//! Exercise the same registry used by the Worker against a real published SQLite revision.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "contract assertions")]
use async_trait::async_trait;
use bcs_test_support::contract::distributed::{group_public::fsm_validator_core_service_contract_tests,services::{dist_session_directory_port_contract_tests,dist_runner_core_service_contract_tests}};
use bcs_dist_model::*;
use bcs_dist_runner_fsm::{d0_capabilities, FsmReducerRunner, FsmValidator};
use bcs_service_api::{core::{dist_fsm::*, dist_runner::*}, port::dist_agent::*};
use bcs_dist_store::workflow_revision::DbWorkflowRevisionStore;
use bcs_dist_worker::{RunnerRegistry, TargetRunners};
use bcs_direct_a2a_runner::DirectA2aRunner;
use bcs_domain::collaboration::*;
use serde_json::{json, Value};
use std::{collections::BTreeMap, num::NonZeroU64, sync::Arc};
const NODE_TIMEOUT_MS: u64 = 30_000;
fn fsm_node(id: &str, targets: &[&str], final_output: bool) -> StateMachineNodeDefinition {
    let transitions = if final_output {
        BTreeMap::new()
    } else {
        BTreeMap::from([("complete".to_string(), StateMachineTransition {
            display_name: None,
            targets: targets.iter().map(|t| t.to_string()).collect(),
            guard: None,
        })])
    };
    StateMachineNodeDefinition {
        kind: StateMachineNodeKind::BotTask,
        display_name: id.to_string(),
        loop_definition: None,
        assignee: None,
        notification: None,
        instruction: Some(format!("work on {id}")),
        output_contract: None,
        node_timeout_ms: Some(NODE_TIMEOUT_MS),
        max_attempts: None,
        transitions,
        action: None,
        visibility: None,
        judge: None,
        final_output,
        extensions: serde_json::Map::new(),
    }
}

fn workflow_of(nodes: Vec<(&str, &[&str], bool)>) -> StateMachineDefinition {
    workflow_with_defaults(nodes, None)
}

/// `max_attempts` is the definition-level default; `None` leaves the workflow
/// default of one attempt.
fn workflow_with_defaults(
    nodes: Vec<(&str, &[&str], bool)>,
    max_attempts: Option<i32>,
) -> StateMachineDefinition {
    let defaults = StateMachineDefaults {
        node_timeout_ms: Some(NODE_TIMEOUT_MS),
        max_attempts: max_attempts.unwrap_or(1),
    };
    StateMachineDefinition {
        version: 1,
        graph_mode: StateMachineGraphMode::Acyclic,
        initial_node: None,
        input_schema: None,
        variables: BTreeMap::new(),
        events: BTreeMap::new(),
        projection: ProjectionPolicy::default(),
        defaults,
        human_input_channel: None,
        nodes: nodes
            .into_iter()
            .map(|(id, targets, final_output)| (id.to_string(), fsm_node(id, targets, final_output)))
            .collect(),
        extensions: serde_json::Map::new(),
    }
}

fn scope() -> TaskScope { TaskScope { tenant: TenantId("tenant".into()), principal: PrincipalId("caller".into()) } }
fn group() -> GroupId { GroupId("editors".into()) }
fn limits() -> SessionLimits { SessionLimits {max_queued_tasks: 8, max_task_steps: 64, task_timeout_millis: 60_000, max_inline_bytes: 65_536} }
struct Policy;
#[async_trait]
impl DistSessionAuthorizerPort for Policy {
    async fn authorize(&self, who: &TaskScope, target: &SessionTarget) -> Result<(), DirectoryError> {
        if who == &scope() && matches!(target, SessionTarget::Group { group: g } if g == &group()) {Ok(())} else {Err(DirectoryError::AccessDenied)}
    }
}
fn binding(node: &str) -> FsmNodeBinding {
    FsmNodeBinding {node: CorrelationKey(node.into()), agent: AgentId(format!("bot-{node}")), binding_version:BindingVersion("1".into()), query_by_task:true, query_by_request:false, isolated_memory:true}
}
fn spec(proposal: FrozenSessionProposal) -> SessionSpec {
    SessionSpec { schema_version:SESSION_SCHEMA_VERSION,sid:Sid("s0001.g0123456789abcdef".into()), shard:ShardId(1),scope:scope(), target:proposal.target,
        digest:proposal.mode_envelope.digest.clone(), mode_envelope:proposal.mode_envelope, authorized_agents:proposal.authorized_agents, limits:proposal.limits, created_at:TimestampMillis(10) }
}
fn registry() -> TargetRunners {
    TargetRunners::new(Arc::new(RunnerRegistry::new(DirectA2aRunner)),Arc::new(RunnerRegistry::new(FsmReducerRunner::d0())))
}
fn raw(s: &SessionSpec) -> &Value { let Payload::Inline(ref value)=s.mode_envelope.payload else {panic!("expected inline fixture")};value }
fn start(s: &SessionSpec, tid: &Tid) -> RunnerInput {
    RunnerInput::GroupStart { input:RoundInput {schema_version:RoundSchemaVersion::V1,source:GroupRoundSource::GroupA2a,
        key:RoundKey {scope:s.scope.clone(),sid:s.sid.clone(),group:group(),tid:tid.clone(),generation:NonZeroU64::MIN}, ordered_parts:vec![RoundPart::Text{text:"question".into()}],
        workflow_ref:serde_json::from_value(raw(s)["workflow"].clone()).unwrap(), history_cut:BlobRef{key:"test-cut".into(),digest:Digest("test-digest".into())},execution_deadline:TimestampMillis(60_010) } }
}
fn dispatch(d:&Decision) -> &DispatchRequest {
    let calls:Vec<_>=d.actions.iter().filter_map(|a| if let ActionIntent::StartDispatch(call)=a {Some(call)}else{None}).collect(); assert_eq!(calls.len(),1);calls[0]
}
fn final_event(tid:&Tid, did:&Did, text:&str) -> RunnerInput {
    RunnerInput::Agent {tid:tid.clone(),event:AgentEvent{did:did.clone(), holder_epoch:HolderEpoch(1),seq:InputSeq(1),kind:AgentEventKind::Final,remote_event_id:None,
        payload:Payload::Inline(json!({"state":"completed","artifacts":[{"artifactId":"answer", "parts":[{"text":text}]}],"status":{"message":{"text":"private"}}}))}}
}
#[tokio::test]
async fn conformance_frozen_target_selects_one_mode_and_republishing_does_not_change_existing_group() {
    let directory=DbWorkflowRevisionStore::new(Arc::new({let db=bcs_db_local::LocalSqliteDbPlugin::new().unwrap();bcs_db_migrations::run_sqlite_migrations(&db).await.unwrap(); db}),Arc::new(FsmValidator),d0_capabilities(),Arc::new(Policy)).unwrap();
    let target=SessionTarget::Group{group:group()};
    assert!(directory.authorize(&scope(),&target).await.is_ok());
    let mut foreign=scope();foreign.tenant=TenantId("other".into()); assert!(directory.authorize(&foreign,&target).await.is_err());
    let graph=workflow_of(vec![("research", &["review"],false),("review", &[],true)]);
    let binds=vec![binding("research"),binding("review")];
    directory.publish(&scope(),&group(),"flow",&graph,&binds,&limits()).await.unwrap();
    dist_session_directory_port_contract_tests(&directory,&scope(),&target).await.unwrap();
    let s=spec(directory.resolve(&scope(),&target).await.unwrap());
    fsm_validator_core_service_contract_tests(&FsmValidator,&serde_json::from_value(raw(&s).clone()).unwrap(),&s.limits,&d0_capabilities()).unwrap();
    let new_graph=workflow_of(vec![("research",&[],true)]);
    directory.publish(&scope(),&group(),"flow",&new_graph,&binds[..1],&limits()).await.unwrap();
    let new=spec(directory.resolve(&scope(),&target).await.unwrap()); assert_ne!(s.mode_envelope.revision,new.mode_envelope.revision);
    let r=registry(); let tid=Tid("s0001.g0123456789abcdef.turn1".into()); let config=r.validate_session(&s,raw(&s)).unwrap();
    assert!(!r.shares_session_downstream_context(&s));
    let ctx=EvaluationContext{spec:&s,config:config.as_ref(),tid:&tid,downstream_generation:0,now:TimestampMillis(10)};
    let state=r.init(&ctx).await.unwrap();
    dist_runner_core_service_contract_tests(&r,&ctx,&state,&[start(&s,&tid)]).await.unwrap();
    assert!(r.reduce(&ctx,&state,&[RunnerInput::Start{deadline:TimestampMillis(60_010),tid:tid.clone(),payload:Payload::Inline(json!({"parts":[{"text":"not a license"}]}))}]).await.is_err());
    let mut forged=start(&s,&tid); if let RunnerInput::GroupStart{input}=&mut forged { input.key.group=GroupId("other".into()); } assert!(r.reduce(&ctx,&state,&[forged]).await.is_err());
    let first=r.reduce(&ctx,&state,&[start(&s,&tid)]).await.unwrap();let research=dispatch(&first);assert_eq!(research.agent,binding("research").agent); assert_eq!(research.downstream_context,None);
    let second=r.reduce(&ctx,&first.next_state,&[final_event(&tid,&research.did,"research product")]).await.unwrap();let review=dispatch(&second);assert_eq!(review.agent,binding("review").agent);assert!(!serde_json::to_string(&review.request).unwrap().contains("private"));
    let completed=r.reduce(&ctx,&second.next_state,&[final_event(&tid,&review.did,"final product")]).await.unwrap();assert!(completed.actions.iter().any(|a| matches!(a,ActionIntent::Show{artifact_id,class:OutputClass::FinalAnswer,update:ArtifactUpdate::UpsertParts{content:Payload::Inline(parts)},..} if artifact_id.0=="answer" && parts==&json!([{"text":"final product"}]))));
    assert!(completed.actions.iter().any(|a|matches!(a, ActionIntent::FinishTask{status:TerminalStatus::Completed,..})));
    let mut wrong=s.clone();wrong.authorized_agents.pop();assert!(r.validate_session(&wrong,raw(&s)).is_err());
    wrong=s.clone();wrong.target=SessionTarget::DirectAgent{agent:binds[0].agent.clone()};assert!(r.validate_session(&wrong,raw(&s)).is_err());
    let direct_raw=json!({"agent":"solo"});let direct=spec(FrozenSessionProposal{ target:SessionTarget::DirectAgent{agent:AgentId("solo".into())},
        mode_envelope:ModeConfigEnvelope{mode:CollaborationMode::DirectA2a,mode_version:1,revision:"1".into(),digest:bcs_dist_encoding::digest_json(&direct_raw),payload:Payload::Inline(direct_raw.clone())},
        authorized_agents:vec![AuthorizedAgent{agent:AgentId("solo".into())}],limits:limits()});
    let cfg=r.validate_session(&direct,&direct_raw).unwrap();let direct_ctx=EvaluationContext{spec:&direct,config:cfg.as_ref(),..ctx};let state=r.init(&direct_ctx).await.unwrap();
    assert!(r.shares_session_downstream_context(&direct));
    let answer=r.reduce(&direct_ctx,&state,&[RunnerInput::Start{deadline:TimestampMillis(60_010),tid:tid.clone(),payload:Payload::Inline(json!({"parts":[{"text":"direct"}]}))}]).await.unwrap();
    assert_eq!(dispatch(&answer).agent,AgentId("solo".into()));assert!(dispatch(&answer).downstream_context.is_some());
}
