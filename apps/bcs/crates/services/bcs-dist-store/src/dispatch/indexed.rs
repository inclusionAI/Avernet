//! Dispatch discovery through the generation-fenced schedule index.
use super::{scan::Step, *};
use sha2::{Digest as _, Sha256};
use std::ops::Bound;

// Every control receipt is immutable. Its position is a fencing token for an
// index member, even across Connector CASes on the same dispatch document.
fn member(did: &Did, generation: usize) -> String {
    format!("{generation}/{}", did.0)
}

fn entry(member: String) -> ZSetEntry {
    // TBase bounds the number of equal-score members a continuation can cross.
    // A stable hash spreads entries. The full member breaks ties in the cursor.
    let hash = Sha256::digest(member.as_bytes());
    let score = u32::from_be_bytes([hash[0], hash[1], hash[2], hash[3]]);
    ZSetEntry {
        member,
        score: f64::from(score),
    }
}

const PAGE_MEMBERS: u32 = 8;
const FULL_SWEEP_INTERVAL: Duration = Duration::from_secs(1);

/// A placement cache only. Losing it allows an earlier scan after restart.
#[derive(Default)]
pub(super) struct SweepCadence(std::sync::Mutex<BTreeMap<ShardId, tokio::time::Instant>>);
impl SweepCadence {
    pub(super) fn cooling(&self, shard: ShardId) -> bool {
        self.0.lock().is_ok_and(|times| {
            times
                .get(&shard)
                .is_some_and(|until| *until > tokio::time::Instant::now())
        })
    }
    fn completed(&self, shard: ShardId) {
        if let Ok(mut times) = self.0.lock() {
            let now = tokio::time::Instant::now();
            if times.len() >= 1024 {
                times.retain(|_, until| *until > now);
            }
            if times.len() < 1024 || times.contains_key(&shard) {
                times.insert(shard, now + FULL_SWEEP_INTERVAL);
            }
        }
    }
}

#[derive(Default, Deserialize, Serialize)]
struct Cursor {
    after: Option<(f64, String)>,
    round: u64,
}

impl StoreDispatch {
    pub(super) fn check_receipt_capacity(
        &self,
        doc: &Document,
        intent: &Intent,
    ) -> Result<(), StoreError> {
        let critical = intent.critical();
        let count = self.config.max_receipts - if critical { 0 } else { 16 };
        let limit = self.config.receipt_bytes - if critical { 0 } else { 64 * 1024 };
        let charge =
            |intent: &Intent| -> Result<usize, StoreError> { Ok(bytes(intent)? * 2 + 16 * 1024) };
        let used = doc
            .receipts
            .iter()
            .try_fold(charge(intent)?, |sum, receipt| {
                charge(&receipt.intent).map(|size| sum + size)
            })?;
        if doc.receipts.len() >= count || used > limit {
            return Err(unavailable("dispatch_receipt_capacity"));
        }
        Ok(())
    }

    pub(super) async fn register_generation(
        &self,
        shard: ShardId,
        did: &Did,
        generation: usize,
    ) -> Result<(), StoreError> {
        let key = self.layout.sched(shard);
        self.io(
            async {
                self.stores
                    .index
                    .add(
                        &key,
                        &[entry(member(did, generation))],
                        ZAddMode::InsertOnly,
                    )
                    .await
                    .map(|_| ())
                    .map_err(|e| crate::error::from_write(&e, &key))
            },
            true,
            &key,
        )
        .await
        .map_err(|e| after_write(e, &key))
    }

    pub(super) async fn remove_generation(
        &self,
        shard: ShardId,
        did: &Did,
        generation: usize,
    ) -> Result<(), StoreError> {
        let key = self.layout.sched(shard);
        self.io(
            async {
                self.stores
                    .index
                    .remove(&key, &[member(did, generation)])
                    .await
                    .map(|_| ())
                    .map_err(|e| crate::error::from_write(&e, &key))
            },
            true,
            &key,
        )
        .await
        .map_err(|e| after_write(e, &key))
    }

    pub(super) async fn execute(
        &self,
        intent: &Intent,
    ) -> Result<(ReceiptResult, bool), StoreError> {
        let did = intent.did()?;
        let shard = KeyLayout::shard_of(&Sid(did.0.clone()))?;
        let create = matches!(intent.kind, EffectKind::CreateDispatch { .. });
        let (result, new, generation) = self.apply(intent, create).await?;
        // Until this succeeds the Worker must retain its committed outbox effect.
        // Replaying after either lost reply finds the receipt and repeats ZADD NX.
        self.register_generation(shard, did, generation).await?;
        if let EffectKind::CreateDispatch { spec } = &intent.kind
            && result == ReceiptResult::Applied
            && let Ok(mut slot) = self.last_create.lock()
        {
            *slot = Some(ConfirmedCreate {
                did: did.clone(),
                pool: spec.pool.clone(),
            });
        }
        Ok((result, new))
    }

    async fn inspect_member(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        member: &str,
    ) -> Result<Option<Did>, StoreError> {
        let (generation, did) = member
            .split_once('/')
            .ok_or_else(|| invalid("dispatch_schedule_member"))?;
        let generation = generation
            .parse::<usize>()
            .map_err(|_| invalid("dispatch_schedule_generation"))?;
        let did = Did(did.to_owned());
        if KeyLayout::shard_of(&Sid(did.0.clone()))? != shard {
            return Err(invalid("dispatch_schedule_scope"));
        }
        // Rotate a temporarily unreadable dispatch. Its membership survives
        // until a later complete visit can prove it safe to remove.
        let Ok(Some(stored)) = self.document(&did).await else {
            return Ok(None);
        };
        let doc = stored.value;
        let current = doc.receipts.len();
        if generation > current {
            return Err(invalid("dispatch_schedule_rollback"));
        }
        if doc.due.is_none() {
            let _ = self.remove_generation(shard, &did, generation).await;
        } else if generation < current
            && self.register_generation(shard, &did, current).await.is_ok()
        {
            // An older registration can cover a crash after a newer disp CAS.
            // Its removal is safe once the new generation has durable membership.
            let _ = self.remove_generation(shard, &did, generation).await;
        }
        Ok(doc.due.filter(|due| due.0 <= now.0).map(|_| did))
    }

    pub(super) async fn scan_step(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        limit: u32,
    ) -> Result<Step, StoreError> {
        use bcs_service_api::port::repo::distributed::budget::ScanClass;
        // A retained scan keeps its IO permit across canceled polls.
        let _scan_io = self.stores.scan_budget.try_io().ok_or_else(|| unavailable("scan_io_busy"))?;
        let cursor_key = self.layout.dispatch_scan(shard);
        let stored = self.read::<Cursor>(&cursor_key).await?;
        let version = stored.as_ref().map(|s| s.version);
        let mut cursor = stored.map(|s| s.value).unwrap_or_default();
        let key = self.layout.sched(shard);
        let limit = limit.min(PAGE_MEMBERS);
        let range = ZSetRange {
            min: Bound::Unbounded,
            max: Bound::Unbounded,
            after: cursor
                .after
                .clone()
                .map(|(score, member)| ZSetEntry { member, score }),
            limit: NonZeroU32::new(limit + 1).ok_or_else(|| invalid("dispatch_scan_limit"))?,
        };
        let rows = self
            .io(
                async {
                    self.stores
                        .index
                        .range(&key, &range)
                        .await
                        .map_err(|e| crate::error::from_read(&e))
                },
                false,
                &key,
            )
            .await?;
        let length = rows.len();
        let started = tokio::time::Instant::now();
        let mut items = vec![];
        let mut visited = 0;
        for row in rows.into_iter().take(limit as usize) {
            // The scheduler acquired the first permit. Meter every additional
            // candidate. A slow item finishes this partial page and yields its shard.
            if visited > 0
                && (started.elapsed() >= Duration::from_millis(100)
                    || !self.stores.scan_budget.claim(ScanClass::Dispatch, 1, 0)?)
            {
                break;
            }
            if let Some(id) = self.inspect_member(shard, now, &row.member).await?
                && !items.contains(&id)
            {
                items.push(id);
            }
            cursor.after = Some((row.score, row.member));
            visited += 1;
        }
        let finished = visited == length;
        // Only a mid-sweep continuation needs a cursor write. A one-page
        // shard starts and ends at the same position (also true if empty).
        let mid_sweep = range.after.is_some();
        if finished {
            cursor.after = None;
            cursor.round = cursor
                .round
                .checked_add(1)
                .ok_or_else(|| invalid("dispatch_scan_exhausted"))?;
        }
        if (!finished || mid_sweep)
            && self
                .write_version(&cursor_key, version, &cursor)
                .await?
                .is_none()
        {
            return Ok(Step {
                items: vec![],
                finished: false,
                round: cursor.round,
            });
        }
        if finished {
            self.indexed_sweeps.completed(shard);
        }
        Ok(Step {
            items,
            finished,
            round: cursor.round,
        })
    }
}
