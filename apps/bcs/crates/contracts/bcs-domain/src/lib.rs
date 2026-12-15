//! BCS core domain model contract.
//!
//! Pure data types shared across `bcs-service-api` (Service API) and
//! `crates/plugin-api/store/*` (Plugin API). This crate is a leaf — it
//! depends only on basic types crates and contains no traits, no I/O,
//! no service implementations.
//!
//! See `docs/arch/refactor-arch-proposal.md` Second-pass amendment 1
//! and `docs/specs/2026-05-16-bcs-arch-refactor-second-pass-design.md`
//! Phase 0 for the rationale.

pub mod actor;
pub mod attachment;
pub mod bot_provider;
pub mod caller_identity;
pub mod channel;
pub mod collaboration;
pub mod edge_permission;
pub mod friend;
pub mod fusion;
pub mod group;
pub mod group_context;
pub mod group_id;
pub mod invite;
pub mod mention;
pub mod message;
pub mod message_delivery;
pub mod organization;
pub mod opening_message;
pub mod provider;
pub mod provider_a2a;
pub mod provider_identity;
pub mod provider_registration_token;
pub mod register;
pub mod speaking_lease;
pub mod shared_stream;
pub mod history_manifest;
pub mod registry;
pub mod routing;
pub mod session;
pub mod session_file;
pub mod share;
pub mod system_message;
pub mod task_ledger;

pub use actor::{ActorKind, ActorRef, ActorStatus, EnsureHumanResult, EnsureOwnerEdgesResult, RelationEdge};
pub use attachment::{Attachment, AttachmentType};
pub use channel::{
    BindingStatus, BindingTarget, GroupChatScope, ChannelBinding, ChannelConfig, ChannelType,
    ConversationSessionMap, HumanInputRequest, HumanInputRequestStatus, ImParticipantMap,
    SessionScope, Visibility,
};
pub use collaboration::{
    CompiledArtifactProjection, CompiledEdgeMetadata, CompiledNodeMetadata,
    FixedLoopDefinition, FixedLoopMode, LoopContext, PreviousLoopResult,
    StateMachineExecutionPlan, StateMachineLoopFrame, StateMachineLoopRoute, StateMachineLoopRouteKind,
    StateMachineNodeExecutionMetadata,
    ChatRuntimeProfile, CollaborationDefinition, CollaborationDefinitionRef,
    CollaborationMetadata, CollaborationParticipantBinding, CollaborationRequirements,
    CollaborationRuntimeDefinition, GroupRuntimeBinding, JudgePolicy,
    HumanInputChannelDefinition, HumanInputConversationType, HumanInputFixedGroupDefinition,
    HumanInputNotificationDefinition, HumanInputNotificationMode, ManagerWorkerRuntimeProfile,
    OutputContract, ProjectionPolicy, ProjectionVisibility,
    ResolvedParticipant, ResolvedParticipantBinding, RuntimeParticipantBinding,
    StateMachineAction, StateMachineAssignee, StateMachineDefaults,
    StateMachineDefinition, StateMachineDeliveryCorrelation, StateMachineGraphMode,
    StateMachineNodeDefinition, StateMachineNodeKind, StateMachineNodeRun,
    StateMachineNodeStatus, StateMachineRun, StateMachineRunStatus,
    StateMachineTransition,
};
pub use friend::{FriendRequest, FriendRequestDirection, FriendRequestStatus, Friendship};
pub use fusion::{
    ContextBotSummary, ContextConflict, ContextConflictPosition, ContextFusionRequest,
    ContextFusionResponse, ContextParticipantPerspective,
};
pub use group_context::{
    GroupContextEntry, GroupContextEntryMeta, GroupContextOwners, GroupContextPermission, GroupContextPolicy,
    GroupContextTime, ScopeLevel,
};
pub use group::{
    DefaultDelivery, Group, GroupKind, GroupStatus, GroupStrategy, HumanMentionNotifyMode,
    MessageViewScope, Participant, ParticipantKind, ParticipantMode, ParticipantRole, RoutingMode,
    RoutingPolicy, SenderRoutesValidationError,
};
pub use group_id::{
    GENERATED_SESSION_ID_SUFFIX_CHARS, GROUP_ID_PREFIX, GroupIdBuildError,
    MAX_CHANNEL_TYPE_CHARS, MAX_GENERATED_GROUP_ID_CHARS, MAX_SESSION_ID_CHARS,
    channel_group_id, generated_group_id, is_valid_channel_type,
};
pub use message::{
    CHAT_ERROR_MESSAGE_TYPE,
    BCS_SESSION_OPENING_MESSAGE_SENDER, BCS_SESSION_OPENING_MESSAGE_SENDER_NAME,
    BCS_STATE_MACHINE_MESSAGE_SENDER, BCS_STATE_MACHINE_MESSAGE_SENDER_NAME, DeliveryType,
    GroupMessage, GroupMessageType, HumanMessageView, MessageAttachment, MessageAudience, MessageOwnerFilter,
    MessagePage, MessageQuery, MessageRole, MessageVisibilityDomain, NewMessage, PersistedMessage,
    PersistedMessageStatus, SESSION_OPENING_MESSAGE_TYPE,
    STATE_MACHINE_HUMAN_INPUT_PROMPT_MESSAGE_TYPE,
    STATE_MACHINE_HUMAN_INPUT_RESPONSE_MESSAGE_TYPE, STATE_MACHINE_OUTPUT_MESSAGE_TYPE, STATE_MACHINE_PANEL_MESSAGE_TYPE, SenderType,
};
pub use organization::{Organization, OrganizationMember};
pub use opening_message::{
    AixUiOpeningMessage, AixUiOpeningMessageType, AixUiOpeningTab, MAX_OPENING_MESSAGE_BYTES,
    MAX_OPENING_MESSAGE_COMPONENT_BYTES, OpeningMessage, OpeningMessageError,
    OpeningMessageRenderContext, OpeningMessageScope, RenderedOpeningMessage,
};
pub use provider::{
    BotDeliveryTarget, CoordinationMode, CoordinationSurface, ProviderAuthMode,
    ProviderBotBinding, ProviderBotConnectionMode, ProviderCoordinationConfig,
    ProviderCredential, ProviderOrganizationManagementConfig, ProviderRecord, RedactedToken,
};
pub use registry::{
    AgentCredentials, BindingChannel, BindingChannels, BotCapabilities, BotConnectParams,
    BotConnectResult, BotDynamicStatus, ConnectionKind, DynamicStatusResponse, RegisteredBot,
    Skill,
};
pub use routing::{
    BotSendResult, ChatEventRouting, HiddenMentionInfo, ResponseMode, RouteAndSendResult,
    RouteParticipantOverlay, RouteSelectorWire, RoutingDecision, RoutingTarget,
};
pub use session::{
    Session, SessionKind, SessionStatus, };
pub use system_message::{
    PersistMode, SystemGroupMessage, SystemMessageEvent, SystemMessageEventKind,
    system_message_visibility,
};
pub use task_ledger::LedgerSummary;
pub use invite::{InviteTargetType, InviteTokenPayload, InviteTokenError, encode as invite_token_encode, decode_and_verify as invite_token_decode_and_verify, decode_and_verify_no_expiry as invite_token_decode_no_expiry};
pub use register::{RegisterTokenPayload, RegisterTokenError, encode as register_token_encode, decode_and_verify as register_token_decode_and_verify};
pub use session_file::{FileStatus, SessionFile, new_file_id};
pub use share::{ShareTokenError, ShareTokenPayload, share_token_decode_and_verify, share_token_encode};
pub mod state_machine_history;

pub mod caller_identity_material;
pub mod a2a;
pub mod a2a_auth;
pub mod a2a_card_bcs_interfaces;
pub mod a2a_names;
pub mod a2a_management;
mod a2a_json;

pub mod catalog_labels;
