//! Key names of the distributed executor plane.
//!
//! Shard keys: `bcn:v1:<cluster>:<namespace>:s<shard>:<kind>[:<id>]`, e.g.
//! `bcn:v1:c01:main:s0042:inbox:s0042.7f3a9c`. Cross-shard keys:
//! `bcn:v1:cmd:<cluster>:<namespace>:<pool>:p<n>`,
//! `bcn:v1:<cluster>:<namespace>:<pool>:p<partition>:<owner|held>`,
//! `bcn:v1:<cluster>:<namespace>:member(s):…`.
//! The external session directory uses `bcn:v1:directory:<namespace>:external-session:<digest>`
//! across Cells.
//!
//! There is no hash tag (`{…}`) anywhere: a brace in a name would create one, so
//! every segment rejects `{` and `}`.

use bcs_dist_model::{Did, InputId, Instance, PoolId, ShardId, ShardParseError, Sid, Tid};
use bcs_service_api::port::repo::distributed::common::StoreError;

const PREFIX: &str = "bcn:v1";
const MAX_SEGMENT_BYTES: usize = 256;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KeyLayout {
    cluster: String,
    namespace: String,
}

impl KeyLayout {
    /// Classify an encoded key without exposing caller-controlled segments to metrics.
    /// Delimiters in opaque identifiers after the kind do not affect the label.
    pub fn key_family(key: &[u8]) -> &'static str {
        let Ok(text) = std::str::from_utf8(key) else { return "other" };
        let Some(parts) = text.strip_prefix("bcn:v1:") else { return "other" };
        let mut fields = parts.split(':');
        let (Some(cluster), Some(namespace), Some(kind)) = (fields.next(), fields.next(), fields.next())
            else { return "other" };
        if cluster.is_empty() || namespace.is_empty() { return "other"; }
        let next = fields.next();
        let numbered = |s: &str, prefix| s.strip_prefix(prefix).is_some_and(|v|
            !v.is_empty() && v.bytes().all(|b| b.is_ascii_digit()));
        if cluster == "cmd" && next.is_some() && fields.clone().next().is_some_and(|p| numbered(p, 'p'))
            && fields.clone().nth(1).is_none() { return "cmd"; }
        // A configured pool name may look like a shard or a reserved family.
        if next.is_some_and(|v| numbered(v, 'p')) {
            match fields.next() {
                Some("owner") => return "partition-owner",
                Some("held") => return "held",
                _ => {}
            }
        }
        if numbered(kind, 's') {
            return match next {
                Some("owner") => "shard-owner",
                Some("wake") => "wake",
                Some("active") => "active",
                Some("sched") => "sched",
                Some("dispatch-scan") => "dispatch-scan",
                Some("task-terminal-append") => "task-terminal-append",
                Some("effect-completion") => "effect-completion",
                Some("spec") => "spec",
                Some("schedule") => "schedule",
                Some("ckpt") => "ckpt",
                Some("inbox") => "inbox",
                Some("task") => "task",
                Some("disp") => "disp",
                Some("ev") => "ev",
                _ => "other",
            };
        }
        match kind {
            "member" => "member",
            "members" => "members",
            "cell-gen" => "cell-gen",
            "external-session" => "external-session",
            "admission" => "admission",
            _ => "other",
        }
    }

    /// `cluster` and `namespace` come from configuration, e.g. `c01` and `main`.
    pub fn new(cluster: &str, namespace: &str) -> Result<Self, StoreError> {
        segment(cluster)?;
        segment(namespace)?;
        if cluster.contains(':') || namespace.contains(':') {
            return Err(invalid("layout_segment_contains_colon"));
        }
        Ok(Self {
            cluster: cluster.to_owned(),
            namespace: namespace.to_owned(),
        })
    }

    /// The shard a session belongs to: the `s<digits>` before the first `.`.
    pub fn shard_of(sid: &Sid) -> Result<ShardId, StoreError> {
        shard_of_prefixed(&sid.0)
    }

    /// Text form of a shard, at least four digits: `s0042`.
    pub fn shard_text(shard: ShardId) -> String {
        shard.prefix()
    }

    pub fn owner(&self, shard: ShardId) -> String {
        format!("{}:owner", self.shard_prefix(shard))
    }
    pub fn active(&self, shard: ShardId) -> String {
        format!("{}:active", self.shard_prefix(shard))
    }
    pub fn wake(&self, shard: ShardId) -> String {
        format!("{}:wake", self.shard_prefix(shard))
    }
    pub fn sched(&self, shard: ShardId) -> String {
        format!("{}:sched", self.shard_prefix(shard))
    }

    pub fn spec(&self, sid: &Sid) -> Result<String, StoreError> {
        self.by_session("spec", sid)
    }
    pub fn ckpt(&self, sid: &Sid) -> Result<String, StoreError> {
        self.by_session("ckpt", sid)
    }
    pub fn inbox(&self, sid: &Sid) -> Result<String, StoreError> {
        self.by_session("inbox", sid)
    }
    pub fn ev(&self, sid: &Sid) -> Result<String, StoreError> {
        self.by_session("ev", sid)
    }
    /// A task id starts with its session id, so it also names the shard.
    pub fn task(&self, tid: &Tid) -> Result<String, StoreError> {
        self.by_prefixed_id("task", &tid.0)
    }
    pub fn task_terminal_append(&self, tid: &Tid) -> Result<String, StoreError> {
        self.by_prefixed_id("task-terminal-append", &tid.0)
    }
    /// A dispatch id starts with its task id, so it also names the shard.
    pub fn disp(&self, did: &Did) -> Result<String, StoreError> {
        self.by_prefixed_id("disp", &did.0)
    }
    /// Command-stream partition: `bcn:v1:cmd:c01:main:a2a:p0`.
    pub fn command(&self, pool: &PoolId, partition: u32) -> Result<String, StoreError> {
        segment(&pool.0)?;
        Ok(format!(
            "{PREFIX}:cmd:{}:{}:{}:p{partition}",
            self.cluster, self.namespace, pool.0
        ))
    }
    /// Text form of a Connector partition, at least four digits: `p0003`.
    pub fn partition_text(partition: u32) -> String {
        format!("p{partition:04}")
    }
    /// Owner record of a Connector partition of `pool`:
    /// `bcn:v1:c01:main:a2a:p0003:owner`. The pool segment keeps it apart
    /// from the Worker's shard owner `bcn:v1:c01:main:s0042:owner`.
    pub fn partition_owner(&self, pool: &PoolId, partition: u32) -> Result<String, StoreError> {
        Ok(format!("{}:owner", self.partition_prefix(pool, partition)?))
    }
    /// The unfinished calls of a Connector partition (a sorted set of
    /// dispatch ids): `bcn:v1:c01:main:a2a:p0003:held`.
    pub fn partition_held(&self, pool: &PoolId, partition: u32) -> Result<String, StoreError> {
        Ok(format!("{}:held", self.partition_prefix(pool, partition)?))
    }
    fn partition_prefix(&self, pool: &PoolId, partition: u32) -> Result<String, StoreError> {
        pool.validate().map_err(invalid)?;
        Ok(format!(
            "{PREFIX}:{}:{}:{}:{}",
            self.cluster,
            self.namespace,
            pool.0,
            Self::partition_text(partition)
        ))
    }
    /// `<node>:<incarnation>` of a valid instance: `conn-03:1794370950`.
    pub fn instance_text(instance: &Instance) -> Result<String, StoreError> {
        let (node, inc) = instance_segments(instance)?;
        Ok(format!("{node}:{inc}"))
    }
    /// `bcn:v1:c01:main:member:worker:worker-07:1794370900`.
    pub fn member(&self, role: &str, instance: &Instance) -> Result<String, StoreError> {
        segment(role)?;
        let (node, inc) = instance_segments(instance)?;
        Ok(format!(
            "{PREFIX}:{}:{}:member:{role}:{node}:{inc}",
            self.cluster, self.namespace
        ))
    }
    /// `bcn:v1:c01:main:members:worker`.
    pub fn members(&self, role: &str) -> Result<String, StoreError> {
        segment(role)?;
        Ok(format!(
            "{PREFIX}:{}:{}:members:{role}",
            self.cluster, self.namespace
        ))
    }

    /// Stable unambiguous namespace identity for public durable providers.
    pub fn namespace_identity(&self) -> String {
        format!("{PREFIX}:{}:{}", self.cluster, self.namespace)
    }

    /// Durable writer generation shared by the owners of this Cell keyspace.
    pub fn cell_generation(&self) -> String {
        format!("{}:cell-gen", self.namespace_identity())
    }

    /// All Cells in one namespace use the same binding. Validate the admission
    /// scope but keep it in the value so a different caller cannot claim a fork.
    pub(crate) fn external_session(
        &self,
        scope: &bcs_dist_model::TaskScope,
        target: &bcs_dist_model::SessionTarget,
        external_context_id: &str,
    ) -> Result<String, StoreError> {
        segment(&scope.tenant.0)?;
        segment(&scope.principal.0)?;
        if target.id().is_empty() || !bcs_dist_model::valid_context_id(external_context_id) {
            return Err(invalid("external_session_identity"));
        }
        let kind = match target {
            bcs_dist_model::SessionTarget::DirectAgent { .. } => "direct_agent",
            bcs_dist_model::SessionTarget::Group { .. } => "group",
        };
        let digest = crate::identity::digest_fields(&[
            kind.as_bytes(),
            target.id().as_bytes(),
            external_context_id.as_bytes(),
        ]);
        Ok(format!(
            "{}:external-session:{}",
            self.namespace_identity(),
            crate::identity::hex_of(&digest)
        ))
    }

    pub fn effect_completion(
        &self,
        effect: &bcs_dist_model::EffectId,
    ) -> Result<String, StoreError> {
        Ok(format!(
            "{}:{}:{}",
            self.by_session("effect-completion", &effect.sid)?,
            effect.commit.0,
            effect.index
        ))
    }

    pub fn schedule(&self, sid: &Sid) -> Result<String, StoreError> {
        self.by_session("schedule", sid)
    }
    pub fn dispatch_scan(&self, shard: ShardId) -> String {
        format!("{}:dispatch-scan", self.shard_prefix(shard))
    }
    /// One durable admission document keyed by the caller scope and InputId.
    /// The key is independent of the target session so retries with the same
    /// scoped InputId always find the same repair record.
    pub fn admission(
        &self,
        scope: &bcs_dist_model::TaskScope,
        id: &InputId,
    ) -> Result<String, StoreError> {
        segment(&scope.tenant.0)?;
        segment(&scope.principal.0)?;
        segment(&id.0)?;
        let digest = crate::identity::digest_fields(&[
            scope.tenant.0.as_bytes(),
            scope.principal.0.as_bytes(),
            id.0.as_bytes(),
        ]);
        Ok(format!("{}:admission:{}", self.namespace_identity(), crate::identity::hex_of(&digest)))
    }

    fn shard_prefix(&self, shard: ShardId) -> String {
        format!(
            "{PREFIX}:{}:{}:{}",
            self.cluster,
            self.namespace,
            Self::shard_text(shard)
        )
    }
    fn by_session(&self, kind: &str, sid: &Sid) -> Result<String, StoreError> {
        self.by_prefixed_id(kind, &sid.0)
    }
    fn by_prefixed_id(&self, kind: &str, id: &str) -> Result<String, StoreError> {
        segment(id)?;
        let shard = shard_of_prefixed(id)?;
        Ok(format!("{}:{kind}:{id}", self.shard_prefix(shard)))
    }
}

/// Parses the shard from `s<digits>` before the first `.` of a sid, tid or did.
fn shard_of_prefixed(id: &str) -> Result<ShardId, StoreError> {
    bcs_dist_model::shard_of(id).map_err(|error| match error {
        ShardParseError::MissingShardPrefix => invalid("id_without_shard_prefix"),
        ShardParseError::ShardOutOfRange => invalid("shard_out_of_range"),
    })
}

fn instance_segments(instance: &Instance) -> Result<(&str, &str), StoreError> {
    segment(&instance.node)?;
    segment(&instance.incarnation)?;
    if instance.node.contains(':') || instance.incarnation.contains(':') {
        return Err(invalid("instance_contains_colon"));
    }
    Ok((&instance.node, &instance.incarnation))
}

/// A key segment must be non-empty, bounded, and free of braces (they would
/// form a hash tag), whitespace and control characters.
fn segment(value: &str) -> Result<(), StoreError> {
    if value.is_empty() || value.len() > MAX_SEGMENT_BYTES {
        return Err(invalid("key_segment_length"));
    }
    if value
        .chars()
        .any(|c| c == '{' || c == '}' || c.is_whitespace() || c.is_control())
    {
        return Err(invalid("key_segment_character"));
    }
    Ok(())
}

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid {
        code: code.to_owned(),
    }
}
