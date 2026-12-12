use bcs_protocol::{CreateFriendRequestBody, ListRequestsQuery};
use serde_json::{from_value, json};

#[test]
fn legacy_friend_request_retains_optional_string_fields() {
    let body: CreateFriendRequestBody = from_value(json!({
        "to_bot": "target", "from_actor": "source", "actor_kind": "bot", "message": "hello"
    }))
    .unwrap();
    assert_eq!(body.from_actor.as_deref(), Some("source"));
    assert_eq!(body.actor_kind.as_deref(), Some("bot"));
    assert_eq!(body.message.as_deref(), Some("hello"));
}

#[test]
fn legacy_list_query_retains_pagination_fields_and_defaults() {
    let defaults: ListRequestsQuery = from_value(json!({})).unwrap();
    assert_eq!((defaults.page, defaults.page_size), (1, 20));
    let supplied: ListRequestsQuery = from_value(json!({"page": 2, "page_size": 5})).unwrap();
    assert_eq!((supplied.page, supplied.page_size), (2, 5));
}
