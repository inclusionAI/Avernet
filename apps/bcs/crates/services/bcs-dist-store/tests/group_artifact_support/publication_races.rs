use super::*;

#[tokio::test]
async fn attaching_parts_is_atomic_against_shared_or_own_archive_reclaim() {
    use bcs_dist_store::layout::KeyLayout;
    use bcs_service_api::port::repo::distributed::session::*;
    use bcs_store_api::document::DocumentStorePlugin;
    for expire_inflight in [false, true] {
        let f = std::sync::Arc::new(GroupFixture::new(small_budget(1024 * 64)).await);
        let a = task_archive(1, generation(), vec![text_part("old", 1, "shared data")]);
        let c = task_archive(2, generation(), vec![]);
        let src = f.commit(&a).await;
        f.group.archive_final(src, a.clone()).await.unwrap();
        let src = f.commit(&c).await;
        f.group.archive_final(src.clone(), c.clone()).await.unwrap();
        let key = KeyLayout::new("archive", "test")
            .unwrap()
            .ckpt(&c.round.sid)
            .unwrap();
        let doc = f
            .inner
            .documents
            .read_document(&key)
            .await
            .unwrap()
            .unwrap();
        let mut envelope: CheckpointEnvelope = serde_json::from_value(doc.value).unwrap();
        let art = ArtifactId("new".into());
        let parts = serde_json::json!([{"text":"shared data"}]);
        let events = vec![OutputEvent {
            id: EventId {
                commit: CommitSeq(2),
                index: NonZeroU32::MIN,
            },
            tid: c.round.tid.clone(),
            body: OutputBody::Artifact {
                artifact_id: art.clone(),
                source: CorrelationKey("final".into()),
                class: OutputClass::FinalAnswer,
                update: ArtifactUpdate::UpsertParts {
                    content: Payload::Inline(parts.clone()),
                },
            },
        }];
        let effect = EffectId {
            sid: c.round.sid.clone(),
            commit: CommitSeq(2),
            index: NonZeroU32::MIN,
        };
        let kind = EffectKind::AppendEvents {
            events: events.clone(),
            previous: None,
        };
        envelope.checkpoint.commit_seq = CommitSeq(2);
        envelope.checkpoint.feed_publications.push(FeedPublication {
            schema_version: 1,
            sid: c.round.sid.clone(),
            tid: c.round.tid.clone(),
            scope: scope(),
            group: group(),
            generation: generation(),
            commit_id: CommitId("pub".into()),
            commit_digest: Digest("ck".into()),
            consumed: None,
            effect: effect.clone(),
            content_digest: bcs_dist_encoding::digest_json(&serde_json::to_value(&kind).unwrap()),
            kind,
        });
        f.inner
            .documents
            .replace_document(&key, doc.version, &serde_json::to_value(envelope).unwrap())
            .await
            .unwrap();
        let pubn = PublicPublication {
            schema_version: 1,
            effects: vec![effect],
            history: events,
            artifacts: ArtifactPart::from_final_answer(&art, &parts, 0).unwrap(),
        };
        let (entered, release) = f.inner.db.pause_next_tx();
        let ff = f.clone();
        let rr = c.round.clone();
        let join = tokio::spawn(async move { ff.group.attach_publication(&rr, &pubn).await });
        entered.notified().await;
        let retired = if expire_inflight { &c } else { &a };
        f.group
            .mark_task_expired(&scope(), &group(), &retired.round.tid)
            .await
            .unwrap();
        f.group
            .reclaim_expired(&scope(), &group(), &retired.round.tid)
            .await
            .unwrap();
        release.notify_one();
        let attached = join.await.unwrap();
        let read = f
            .group
            .task_artifacts(&grants(true), &scope(), &group(), &[c.round.tid.clone()])
            .await;
        if expire_inflight {
            assert!(
                matches!(attached, Err(StoreError::NotApplied { code }) if code == "archive_expired")
            );
            assert_eq!(
                f.inner
                    .db
                    .scalar("SELECT COUNT(*) AS c FROM bcs_fsm_task_artifacts")
                    .await,
                1,
                "only A's row survives"
            );
        } else {
            assert_eq!(attached.unwrap(), AttachedPublication::Attached);
            assert_eq!(
                read.unwrap()[0].1.part,
                RoundPart::Text {
                    text: "shared data".into()
                }
            );
        }
    }
}
