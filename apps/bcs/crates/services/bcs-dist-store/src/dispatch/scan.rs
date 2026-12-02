use super::*;
#[derive(Serialize, Deserialize)]
struct Token {
    namespace: String,
    shard: ShardId,
    round: u64,
}
pub(super) struct Step {
    pub items: Vec<Did>,
    pub finished: bool,
    pub round: u64,
}
impl StoreDispatch {
    pub(super) async fn scan(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        page: PageRequest,
    ) -> Result<Page<Did>, StoreError> {
        if let Some(token) = &page.after {
            if token.0.len() > 1024 {
                return Err(invalid("dispatch_scan_token"));
            }
            let token: Token =
                serde_json::from_str(&token.0).map_err(|_| invalid("dispatch_scan_token"))?;
            if token.namespace != self.layout.namespace_identity() || token.shard != shard {
                return Err(invalid("dispatch_scan_scope"));
            }
        }
        let scheduler = self.scans.scheduler()?;
        if self.indexed_sweeps.cooling(shard) && scheduler.can_yield(shard) {
            return self.scan_page(shard, vec![], true, 0);
        }
        let Some(job) = scheduler.reserve(shard)? else {
            return self.scan_page(shard, vec![], false, 0);
        };
        scheduler
            .poll(self, shard, now, page.limit.get().min(128), &job)
            .await
    }
    pub(super) fn scan_page(
        &self,
        shard: ShardId,
        items: Vec<Did>,
        finished: bool,
        round: u64,
    ) -> Result<Page<Did>, StoreError> {
        Ok(Page {
            items,
            next: if finished {
                None
            } else {
                Some(PageToken(
                    serde_json::to_string(&Token {
                        namespace: self.layout.namespace_identity(),
                        shard,
                        round,
                    })
                    .map_err(|_| invalid("dispatch_scan_token"))?,
                ))
            },
        })
    }
}
