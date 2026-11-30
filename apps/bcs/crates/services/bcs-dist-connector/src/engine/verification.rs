//! At most one partition page per pass, eight outstanding bounded verifier
//! visits per engine. The ordinary pool may be entirely busy with starts.
use super::*;
impl ConnectorEngine {
    pub(super) async fn verify_partition(&self, partitions: &[u32]) {
        let inner = &self.inner;
        let mut free = 8usize.saturating_sub(
            lock(&inner.actors)
                .values()
                .filter(|a| a.verification && !a.task.is_finished())
                .count(),
        );
        if partitions.is_empty() || free == 0 {
            return;
        }
        let i =
            inner.verifier_partition.fetch_add(1, Ordering::Relaxed) as usize % partitions.len();
        let part = partitions[i];
        let pool = &inner.config.pool;
        let listing = tokio::time::timeout(
            inner.config.peer_timeout,
            inner.ports.queue.due_verifications(
                pool,
                part,
                NonZeroU32::new(16).unwrap_or(NonZeroU32::MIN),
            ),
        )
        .await;
        let Ok(Ok(page)) = listing else {
            tracing::warn!(partition = part, "verification index unavailable");
            return;
        };
        // Skip in-flight entries without hiding the next due verifier. Both
        // scanned rows and actual claims are bounded per pass.
        let mut attempts = 0;
        for did in page {
            if free == 0 || attempts == 8 {
                break;
            }
            let _guard = inner.claim_gate.read().await;
            if inner.draining.load(Ordering::SeqCst) {
                return;
            }
            if self.running(&did) {
                continue;
            }
            let Some(proof) = self.proof_for(&did) else {
                continue;
            };
            if proof.shard.0 != part {
                continue;
            }
            attempts += 1;
            let claimed = tokio::time::timeout(
                inner.config.peer_timeout,
                inner
                    .ports
                    .queue
                    .claim_verification(pool, &did, &proof, inner.config.backoff_max),
            )
            .await;
            match claimed {
                Ok(Ok(Some(h))) => {
                    self.spawn(h).await;
                    free -= 1;
                }
                Ok(Ok(None)) => {}
                _ => tracing::warn!(did=%did.0,"verification claim unavailable"),
            }
        }
    }
}
