use super::ContractResult;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::task_feed::*;
use futures::StreamExt;
use std::time::Duration;

/// First append is committed and fresh; changed is a same-ID content collision.
pub async fn task_publisher_port_contract_tests(
    port: &dyn TaskPublisherPort,
    first: AppendCommittedEvents,
    changed: AppendCommittedEvents,
    snapshot: PublishCommittedSnapshot,
) -> ContractResult {
    assert_eq!(port.append(first.clone()).await?, AppendOutcome::Appended);
    assert_eq!(port.append(first).await?, AppendOutcome::AlreadyApplied);
    assert_eq!(port.append(changed).await?, AppendOutcome::ContentConflict);
    assert_eq!(
        port.publish(snapshot.clone()).await?,
        PublishOutcome::Published
    );
    assert_eq!(
        port.publish(snapshot).await?,
        PublishOutcome::AlreadyApplied
    );
    Ok(())
}

pub enum ExpectedResume<'a> {
    History(&'a [OutputEvent]),
    Gap,
}

/// Check a live cut and the provider's delivery contract for an earlier cursor.
pub async fn task_reader_port_contract_tests(
    port: &dyn TaskReaderPort,
    scope: &TaskScope,
    expected: &TaskView,
    cursor: TaskCursor,
    resume: ExpectedResume<'_>,
) -> ContractResult {
    match port.restore(scope, &expected.tid).await? {
        Some(RestoredTask::Live { view, .. }) => assert_eq!(&view, expected),
        other => panic!("expected a live restored cut: {other:?}"),
    }
    let check = port.validate_resume(scope, &cursor).await?;
    let mut follow = port.follow(scope.clone(), cursor);
    match resume {
        ExpectedResume::Gap => {
            assert_eq!(check, ResumeCheck::Gap);
            let item = tokio::time::timeout(Duration::from_secs(2), follow.next()).await?;
            assert!(matches!(item, Some(Ok(FollowItem::Gap))));
        }
        ExpectedResume::History(events) => {
            assert_eq!(check, ResumeCheck::Valid);
            assert!(!events.is_empty());
            let mut received = Vec::new();
            tokio::time::timeout(Duration::from_secs(2), async {
                while received.len() < events.len() {
                    match follow.next().await {
                        Some(Ok(FollowItem::Events { items, .. })) if !items.is_empty() => received.extend(items),
                        other => panic!("expected retained events: {other:?}"),
                    }
                }
            }).await?;
            assert_eq!(received, events);
        }
    }
    Ok(())
}
