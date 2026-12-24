//! A validated write that can only be inspected, dropped or committed once.
use crate::{ServiceResult, types::a2a_bot::A2aBotRecord};
use futures::future::BoxFuture;
use std::future::Future;

type Commit<'a, T> = Box<dyn FnOnce(A2aBotRecord) -> BoxFuture<'a, ServiceResult<T>> + Send + 'a>;

pub struct PreparedAgentSave<'a, T> {
    record: A2aBotRecord,
    commit: Commit<'a, T>,
}

impl<'a, T> PreparedAgentSave<'a, T> {
    /// Capture only the pending store operation. No transaction is opened here.
    pub fn new<F, Fut>(record: A2aBotRecord, commit: F) -> Self
    where
        F: FnOnce(A2aBotRecord) -> Fut + Send + 'a,
        Fut: Future<Output = ServiceResult<T>> + Send + 'a,
    {
        Self {
            record,
            commit: Box::new(move |record| Box::pin(commit(record))),
        }
    }

    pub fn candidate(&self) -> &A2aBotRecord {
        &self.record
    }

    pub async fn commit(self) -> ServiceResult<T> {
        (self.commit)(self.record).await
    }
}

/// The two existing CAS operations differ even when visibility is omitted.
#[derive(Clone, Copy)]
pub enum CardWrite {
    Refresh,
    Metadata(Option<crate::types::a2a_bot::A2aRegistrationVisibility>),
}
