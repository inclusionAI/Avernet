use super::*;
use bcs_app_a2a_delivery::dist_agent::A2aDistAgentClient;
use bcs_a2a_binding_api::dist::{DistAgentResolver, ResolvedAgent};
use bcs_dist_model::{AgentId, RequestId, Payload};
use bcs_service_api::port::dist_agent::{DistAgentClientPort, SendOutcome, CancelOutcome, StableSendRequest};
use bcs_route_security::OutboundUrlGuard;
use bcs_a2a_binding_api::{Binding, Client, Events, Registry};

struct LocalBinding { agents: HashMap<String, Arc<Agent>>, revision: Arc<AtomicUsize> }
impl Binding for LocalBinding {
    fn name(&self) -> &str { "LOCAL_TEST" }
    fn resolve(&self, declaration:&Value, _:bool)->Result<String,String> {
        let key=declaration["target"].as_str().ok_or("missing target")?;
        self.fingerprint(key)?;Ok(key.into())
    }
    fn fingerprint(&self,key:&str)->Result<String,String> {
        self.agents.get(key).ok_or("unknown target")?;
        Ok(format!("{}",self.revision.load(Ordering::SeqCst)))
    }
    fn client(&self,key:&str,_tenant:Option<&str>,bearer:Option<&str>,extensions:&str,_timeout:Duration)->Result<Arc<dyn Client>,String> {
        let agent=self.agents.get(key).ok_or("unknown target")?.clone();
        Ok(Arc::new(LocalClient { agent, bearer: bearer.map(str::to_owned), extensions: extensions.to_owned() }))
    }
}
struct LocalClient { agent: Arc<Agent>, bearer: Option<String>, extensions: String }
#[async_trait]
impl Client for LocalClient {
    async fn send_message(&self,r:&a2a::SendMessageRequest)->Result<a2a::SendMessageResponse,a2a::A2AError>{
        let mut headers = axum::http::HeaderMap::new();
        if let Some(b) = &self.bearer { headers.insert("authorization", format!("Bearer {b}").parse().unwrap()); }
        poll_delivery::send(&self.agent, &headers, r)
    }
    async fn send_streaming_message(&self,r:&a2a::SendMessageRequest)->Result<Events,a2a::A2AError>{
        assert!(serde_json::to_value(r).unwrap()["configuration"].get("acceptedOutputModes").is_none());
        self.agent.handle_stream(self.bearer.as_deref(), &self.extensions, r)
    }
    async fn get_task(&self,r:&a2a::GetTaskRequest)->Result<a2a::Task,a2a::A2AError>{
        self.agent.handle_get(self.bearer.as_deref(), &r.id)
    }
    async fn cancel_task(&self,r:&a2a::CancelTaskRequest)->Result<a2a::Task,a2a::A2AError>{
        self.agent.handle_cancel(&r.id)
    }
    async fn subscribe_to_task(&self,r:&a2a::SubscribeToTaskRequest)->Result<Events,a2a::A2AError>{
        self.agent.handle_subscribe(self.bearer.as_deref(), &r.id)
    }
}

async fn custom_target(f:&mut Fixture,key:&str) {
    use bcs_service_api::port::a2a_card::A2aCardPort;
    let raw=json!({"name":"Example","description":"Example","version":"1", "capabilities":{"streaming":true},
        "defaultInputModes":["text/plain"],"defaultOutputModes":["text/plain"],"skills":[],
        "supportedInterfaces":[{"protocolBinding":"LOCAL_TEST","protocolVersion":"1.0","target":key}]});
    let fetcher=bcs_a2a_card::card_fetch::HttpA2aCardFetcher::new(OutboundUrlGuard::new(false,false),vec![]);
    let selected=fetcher.validate(raw.clone(),true).await.unwrap();assert_eq!(selected.raw,raw);
    let BotDeliveryTarget::A2a {interface,..}=&mut f.target else {panic!("A2A");};
    *interface=selected.interface;
}

struct Resolver(A2aInterface);

#[async_trait]
impl DistAgentResolver for Resolver {
    async fn resolve(&self, _: &AgentId) -> Result<ResolvedAgent, String> {
        Ok(ResolvedAgent { required_extensions: vec![], interface: self.0.clone(), bearer: Some("test-a2a-bearer".into()), extensions: vec![] })
    }
}

#[tokio::test]
async fn custom_binding_is_available_only_to_the_connector() {
    let mut fixture = fixture(Mode::Wait).await;
    let binding = LocalBinding {
        agents: HashMap::from([("wait".into(), fixture.agent.clone())]), revision: Arc::new(AtomicUsize::new(1)),
    };
    bcs_a2a_binding_api::install(Registry::new(vec![Arc::new(binding)]).unwrap()).unwrap();
    custom_target(&mut fixture, "wait").await;
    assert!(!fixture.transport.is_available(&fixture.target).await);
    assert!(fixture.transport.deliver(command(&fixture, "blocked").await).await.is_err());
    assert!(fixture.agent.requests.lock().unwrap().is_empty());
    let BotDeliveryTarget::A2a { interface, .. } = fixture.target else { unreachable!() };
    let connector = A2aDistAgentClient::new(Arc::new(Resolver(interface)), fixture.agent.clone());
    let agent = AgentId("bot".into());
    let request = StableSendRequest {
        request_id: RequestId("custom".into()), context_id: None,
        payload: Payload::Inline(json!({"parts":[{"text":"hello"}]})),
    };
    let SendOutcome::Accepted { remote, .. } = connector.start(&agent, request).await else { panic!("expected Task") };
    assert_eq!(remote.task_id, "remote-1");
    assert_eq!(connector.cancel(&agent, &remote, RequestId("abort".into())).await, CancelOutcome::ConfirmedCanceled { remote });
    assert_eq!(*fixture.agent.cancels.lock().unwrap(), ["remote-1"]);
}
