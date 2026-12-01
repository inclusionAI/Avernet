//! Bounded takeover enumeration without a shard-wide admission journal.
//!
//! Admission documents are addressable by scoped InputId and are repaired by
//! the caller retrying that identity. Worker takeover discovers Sessions from
//! the durable `active` index and then reads schedule/checkpoint state.
use super::{StoreInboxProducer, storage::*};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{
    budget::ScanClass, common::*, inbox::PENDING_SCAN_DEFERRED,
};
use bcs_store_api::zset::{ZSetEntry, ZSetRange};
use std::ops::Bound;

impl StoreInboxProducer {
    pub(super) async fn history_page(
        &self,
        shard: ShardId,
        page: PageRequest,
    ) -> Result<Page<Sid>, StoreError> {
        let started = tokio::time::Instant::now();
        if page.limit.get() > 128 {
            return Err(invalid("page_limit"));
        }
        let after = page
            .after
            .map(|p| {
                serde_json::from_str::<(f64, String)>(&p.0)
                    .map(|(score, member)| ZSetEntry { score, member })
                    .map_err(|_| invalid("pending_cursor"))
            })
            .transpose()?;
        let deferred = || StoreError::NotApplied { code: PENDING_SCAN_DEFERRED.into() };
        let _scan_io = self.inner.scan_budget.try_io().ok_or_else(deferred)?;
        let _permit = self.io_permit().await?;
        let limit = self
            .inner
            .scan_budget
            .claim_log_page(ScanClass::Discovery, page.limit)?
            .ok_or_else(deferred)?;
        // This is one provider IO, not a cooperative 100ms polling slice.
        // Use the same finite read budget as Session documents; canceling every
        // healthy remote read at a scheduler tick prevents any discovery.
        let entries = tokio::time::timeout(
            std::time::Duration::from_millis(500),
            self.inner.zset.range(
                &self.inner.layout.active(shard),
                &ZSetRange {
                    min: Bound::Unbounded,
                    max: Bound::Unbounded,
                    after,
                    limit,
                },
            ),
        )
        .await
        .map_err(|_| unknown("pending_scan"))?
        .map_err(|e| crate::error::from_read(&e))?;
        drop(_permit);
        // At most one interrupted install is inspected per page; keep the
        // actual last examined key as cursor even for an unlicensed marker.
        let examined = entries.iter().position(|e| e.member.starts_with(super::strict_discovery::PREFIX))
            .map_or(entries.len(), |i| i + 1);
        let mut items = self.discovery_items(shard, &entries[..examined])?;
        let marker = entries[..examined].last().filter(|e| e.member.starts_with(super::strict_discovery::PREFIX));
        let page_deadline = started + std::time::Duration::from_millis(450);
        if let Some(marker) = marker
            && let Some(sid) = self.visit_license_marker(shard, &marker.member, page_deadline).await?
            && !items.contains(&sid)
        { items.push(sid); }
        let next = entries[..examined]
            .last()
            .filter(|_| examined < entries.len() || entries.len() == limit.get() as usize)
            .map(|entry| {
                serde_json::to_string(&(entry.score, &entry.member))
                    .map(PageToken)
                    .map_err(|_| invalid("pending_cursor"))
            })
            .transpose()?;
        // The current discovery page gets its budget first. Retirement is
        // opportunistic and cannot revoke a successful read or prevent future
        // discovery when removal fails. Release the shared scan permit before taking a new one.
        drop(_scan_io);
        // Leave a margin inside the standard 500ms Worker page timeout.
        // A slow or canceled best-effort removal is safe to retry by exact member.
        if marker.is_none() && tokio::time::Instant::now() < page_deadline {
            match tokio::time::timeout_at(page_deadline, self.cleanup_discovery(shard)).await {
                Ok(Ok(_)) => {}
                Ok(Err(error)) => tracing::warn!(%error, shard=shard.0, "Deferred retired discovery cleanup"),
                Err(_) => tracing::warn!(shard=shard.0, "Retired discovery cleanup exceeded page budget"),
            }
        }
        Ok(Page { items, next })
    }
}
