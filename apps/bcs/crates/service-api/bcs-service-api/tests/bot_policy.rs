use bcs_service_api::types::bot_policy::*;
#[test]
fn visibility_seeds_once_but_never_decides_admission() {
    assert!(initial_usage("public"));
    for v in ["private", "protected", "PUBLIC", ""] { assert!(!initial_usage(v)); }
    assert_eq!(policy_value(None).unwrap(), None);
    assert_eq!(policy_value(Some("{}")).unwrap(), Some(false));
    for bad in ["[]", "[true]", "{", r#"{"allow_public_workflow_usage":1}"#, r#"{"allow_public_workflow_usage":null}"#,
        r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#,
        r#"{"allow_public_workflow_usage":false,"allow_public_workflow_\u0075sage":true}"#] {
        assert!(policy_value(Some(bad)).is_err());
        assert!(merge_policy(Some(bad),true).is_err());
    }
    let saved = merge_policy(None,false).unwrap().unwrap();
    assert_eq!(policy_value(Some(&saved)).unwrap(),Some(false));
    assert_eq!(merge_policy(Some(&saved),false).unwrap(),None);
    let ids = vec!["a".to_string(),"b".into(),"c".into()];
    assert_eq!(admission_ids(Some((true,&ids[..2])),true,&ids),vec!["c"]);
    assert_eq!(admission_ids(Some((false,&ids[..2])),true,&ids),ids);
    assert_eq!(blocking_ids(&ids,&[BotPolicyFact{id:"b".into(),granted:true}]),vec!["a","c"]);
}
