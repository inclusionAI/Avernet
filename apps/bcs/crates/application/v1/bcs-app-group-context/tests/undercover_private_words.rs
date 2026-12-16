use std::sync::Arc;

use bcs_app_group_context::GroupContextApplicationServiceImpl;
use bcs_domain::{GroupContextPolicy, ScopeLevel};
use bcs_group_context_store::MemoryGroupContextRepo;
use bcs_service_api::application::v1::{
    AddGroupContext, GetGroupContext, GroupContextApplicationService, GroupContextRequestContext,
};

#[tokio::test]
async fn each_human_can_read_only_their_word_in_the_current_session() {
    let app = GroupContextApplicationServiceImpl::new(Arc::new(MemoryGroupContextRepo::new()));
    let context = |session_id: &str| GroupContextRequestContext {
        group_id: Some("game-room".into()),
        session_id: Some(session_id.into()),
        round_id: None,
    };
    let words = [
        ("human_1001", "deal_a_37c8", "苹果"),
        ("human_2002", "deal_b_58de", "梨子"),
    ];
    for (owner, name, word) in words {
        app.add(AddGroupContext {
            actor_id: "referee_bot".into(),
            request_context: context("game-one"),
            name: name.into(),
            scope_level: ScopeLevel::Session,
            content: word.into(),
            visible_to: GroupContextPolicy::users([owner]),
            collect_from: Some(GroupContextPolicy::users(["referee_bot"])),
            valid_from: None,
            valid_to: None,
        })
        .await
        .expect("referee creates a seat-specific word");
    }

    let read = |actor: &str, session: &str, name: &str| {
        app.get(GetGroupContext {
            actor_id: actor.into(),
            request_context: context(session),
            name: name.into(),
            scope_levels: Some(vec![ScopeLevel::Session]),
            limit: None,
        })
    };
    for (reader, _, _) in words {
        for (owner, name, word) in words {
            let result = read(reader, "game-one", name).await;
            if reader == owner {
                let items = result.expect("the seat can read its word").items;
                assert_eq!(items.len(), 1);
                assert_eq!(items[0].content, word);
            } else {
                let error = result.expect_err("another seat cannot read the word");
                assert_eq!(error.code(), "permission_denied");
                assert!(!error.to_string().contains(word));
            }
        }
    }
    for (owner, name, word) in words {
        let own_word = read("referee_bot", "game-one", name)
            .await
            .expect("the referee owns the record");
        assert_eq!(own_word.items[0].content, word);
        let error = read("player_bot", "game-one", name)
            .await
            .expect_err("a player Bot is outside the record's audience");
        assert_eq!(error.code(), "permission_denied");
        assert!(!error.to_string().contains(word));
        assert!(
            read(owner, "game-two", name)
                .await
                .expect("the new game has no matching record")
                .items
                .is_empty()
        );
    }
}
