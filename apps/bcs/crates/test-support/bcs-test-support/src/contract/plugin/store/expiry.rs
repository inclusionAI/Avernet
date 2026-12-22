use super::*;
use bcs_store_api::{document::DocumentStorePlugin, json::{JsonMutation, JsonStorePlugin}, stream::*};
use serde_json::json;
use std::{collections::BTreeMap, num::NonZeroU32, ops::Bound};

pub async fn fixed_expiry_store_plugin_contract_tests<Provider, Wait>(
    provider: &Provider, prefix: &str, wait: impl FnOnce() -> Wait,
) where
    Provider: DocumentStorePlugin + JsonStorePlugin + StreamStorePlugin,
    Wait: Future<Output = ()>,
{
    assert!(provider.supports(StoreCapability::FixedExpiry));
    let expiry = provider.fixed_expiry().unwrap();
    let doc = format!("{prefix}:doc");
    let object = format!("{prefix}:object");
    let stream = format!("{prefix}:stream");
    let at = expiry.now_ms().unwrap() + 3000;
    let version = applied(expiry.create_until(&doc, &json!(1), JsonStorage::Document, at).await.unwrap());
    assert_eq!(expiry.create_until(&doc, &json!(2), JsonStorage::Document, at + 60000).await.unwrap(),
        WriteOutcome::ConditionNotMet);
    applied(provider.replace_document(&doc, version, &json!(3)).await.unwrap());
    assert_eq!(provider.read_document(&doc).await.unwrap().unwrap().value, json!(3));
    let version = applied(expiry.create_until(&object, &json!({"a":1}), JsonStorage::Object, at).await.unwrap());
    applied(provider.mutate_json(&object, WriteCondition::Version(version),
        JsonMutation::Merge(serde_json::from_value(json!({"b":2})).unwrap()), Expiry::Preserve).await.unwrap());
    assert_eq!(provider.get_json(&object).await.unwrap().unwrap().value, json!({"a":1,"b":2}));
    let fields = BTreeMap::from([("event".to_owned(), vec![1])]);
    for deadline in [at, at + 60000] {
        provider.append(&stream, AppendId::Auto, &fields).await.unwrap();
        expiry.ensure_stream_expiry(&stream, deadline, StreamAccess::Append).await.unwrap();
    }
    let rows = || provider.range(&stream, Bound::Unbounded, Bound::Unbounded, NonZeroU32::MIN, false);
    assert_eq!(rows().await.unwrap().entries.len(), 1);
    wait().await;
    assert!(provider.read_document(&doc).await.unwrap().is_none());
    assert!(provider.get_json(&object).await.unwrap().is_none());
    assert!(rows().await.unwrap().entries.is_empty());
}
