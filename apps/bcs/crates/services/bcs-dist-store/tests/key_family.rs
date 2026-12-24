use bcs_dist_store::layout::KeyLayout;

#[test]
fn key_families_are_bounded_even_with_opaque_suffixes() {
    for kind in ["spec", "schedule", "ckpt", "inbox", "ev", "task", "disp",
        "task-terminal-append", "effect-completion", "wake", "active", "sched", "dispatch-scan"] {
        let key = format!("bcn:v1:c:main:s0001:{kind}:private:tail");
        assert_eq!(KeyLayout::key_family(key.as_bytes()), kind);
    }
    for kind in ["member", "members", "external-session", "admission", "cell-gen"] {
        let key = format!("bcn:v1:c:main:{kind}:private");
        assert_eq!(KeyLayout::key_family(key.as_bytes()), kind);
    }
    for (key, expected) in [
        ("bcn:v1:cmd:c:main:default:p1", "cmd"),
        ("bcn:v1:c:main:s0001:owner", "shard-owner"),
        ("bcn:v1:c:main:default:p0001:owner", "partition-owner"),
        ("bcn:v1:c:main:default:p0001:held", "held"),
        ("bcn:v1:c:main:s0001:private", "other"),
        ("bcn:v1:c:main:private", "other"),
        ("bcn:v1:c:main:member:p0001:held", "held"),
        ("bcn:v1:c:main:s0042:p0001:owner", "partition-owner"),
        ("untrusted", "other"),
    ] {
        assert_eq!(KeyLayout::key_family(key.as_bytes()), expected);
    }
    assert_eq!(KeyLayout::key_family(&[0xff]), "other");
}
