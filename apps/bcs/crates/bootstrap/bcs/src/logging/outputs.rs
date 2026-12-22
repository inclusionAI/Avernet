//! Dedicated output registration and routing. No runtime/business dependencies.
use super::{LogOutputConfig, LogOutputFormat, LoggingConfig, Targets, LevelFilter, parse_level,
    DELIVERY_MONITOR_OUTPUT, DELIVERY_MONITOR_TARGET, A2A_HTTP_CLIENT_DIGEST_OUTPUT, A2A_HTTP_CLIENT_DIGEST_TARGET};

/// Older explicit output lists predate dedicated raw logs. Register their normal
/// logging outputs beside the main/first file unless supplied explicitly.
pub(crate) fn effective_outputs(config: &LoggingConfig) -> Vec<LogOutputConfig> {
    let mut outputs = config.outputs.clone();
    let base_path = outputs
        .iter()
        .find(|output| output.name == "main")
        .or(outputs.first())
        .map_or_else(|| "./logs".into(), |output| output.path.clone());
    let base_keep_days = outputs
        .iter()
        .find(|output| output.name == "main")
        .or(outputs.first())
        .map_or(7, |output| output.max_keep_days);
    if !outputs.iter().any(|output| output.name == DELIVERY_MONITOR_OUTPUT) {
        outputs.push(LogOutputConfig {
            name: DELIVERY_MONITOR_OUTPUT.into(),
            path: base_path.clone(),
            file: "message-delivery.log".into(), level: "info".into(), rotation: "daily".into(),
            format: LogOutputFormat::Raw, targets: vec![DELIVERY_MONITOR_TARGET.into()],
            max_keep_days: base_keep_days,
        });
    }
    if !outputs.iter().any(|output| output.name == A2A_HTTP_CLIENT_DIGEST_OUTPUT) {
        outputs.push(LogOutputConfig {
            name: A2A_HTTP_CLIENT_DIGEST_OUTPUT.into(),
            path: base_path,
            file: "a2a-http-client-digest.log".into(), level: "info".into(), rotation: "daily".into(),
            format: LogOutputFormat::Raw, targets: vec![A2A_HTTP_CLIENT_DIGEST_TARGET.into()],
            max_keep_days: base_keep_days,
        });
    }
    if !outputs.iter().any(|output| output.name == "business-warning") {
        let base = outputs.iter().find(|output| output.name == "main").or(outputs.first());
        outputs.push(LogOutputConfig {
            name: "business-warning".into(),
            path: base.map_or_else(|| "./logs".into(), |output| output.path.clone()),
            file: "bcs-warning.log".into(), level: "warn".into(), rotation: "daily".into(),
            format: LogOutputFormat::Text, targets: vec!["bcs_business_warning".into()],
            max_keep_days: base.map_or(7, |output| output.max_keep_days),
        });
    }
    if !outputs.iter().any(|output| output.name == "edge-grants") {
        let base = outputs.iter().find(|output| output.name == "main").or(outputs.first());
        outputs.push(LogOutputConfig {
            name: "edge-grants".into(),
            path: base.map_or_else(|| "./logs".into(), |output| output.path.clone()),
            file: "edge-grants.log".into(), level: "info".into(), rotation: "daily".into(),
            format: LogOutputFormat::Text,
            targets: vec!["bcs_edge_grants".into(), "bcs_directed_edges".into(), "bcs_friend_relationships".into()],
            max_keep_days: base.map_or(7, |output| output.max_keep_days),
        });
    }
    outputs
}

/// Build a file-output target filter from an output config.
///
/// `targets = ["*"]` includes all targets for the output level. Prefixing a
/// target with `!` excludes it from that output, e.g. `["*", "!bcs_chat_digest"]`.
pub(super) fn build_output_targets_filter(output: &LogOutputConfig) -> Targets {
    let level = parse_level(&output.level);
    if output.name == "edge-grants" {
        return Targets::new().with_target("bcs_edge_grants", level).with_target("bcs_directed_edges", level).with_target("bcs_friend_relationships", level);
    }
    if output.name == DELIVERY_MONITOR_OUTPUT {
        return Targets::new().with_target(DELIVERY_MONITOR_TARGET, level);
    }
    if output.name == "business-warning" {
        return Targets::new().with_target("bcs_business_warning", LevelFilter::WARN);
    }
    if output.name == A2A_HTTP_CLIENT_DIGEST_OUTPUT {
        return Targets::new().with_target(A2A_HTTP_CLIENT_DIGEST_TARGET, level);
    }
    // Wildcard DEBUG outputs exclude profiling unless the target is named.
    let mut filter = Targets::new().with_target("bcs_reply_profile", LevelFilter::OFF);

    for target in &output.targets {
        let target = target.trim();
        if target.is_empty() {
            continue;
        }

        if let Some(excluded) = target.strip_prefix('!') {
            let excluded = excluded.trim();
            if excluded.is_empty() {
                continue;
            }
            if excluded == "*" {
                filter = filter.with_default(LevelFilter::OFF);
            } else {
                filter = filter.with_target(excluded, LevelFilter::OFF);
            }
        } else if target == "*" {
            filter = filter.with_default(level);
        } else {
            filter = filter.with_target(target, level);
        }
    }

    filter
        .with_target("bcs_edge_grants", LevelFilter::OFF)
        .with_target("bcs_directed_edges", LevelFilter::OFF)
        .with_target("bcs_friend_relationships", LevelFilter::OFF)
        .with_target(DELIVERY_MONITOR_TARGET, LevelFilter::OFF)
        .with_target("bcs_business_warning", LevelFilter::OFF)
        .with_target(A2A_HTTP_CLIENT_DIGEST_TARGET, LevelFilter::OFF)
}


#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn directed_edge_details_have_one_dedicated_text_output() {
        let config = LoggingConfig::default();
        let outputs = effective_outputs(&config);
        let matches: Vec<_> = outputs.iter().filter(|o| o.name == "edge-grants").collect();
        assert_eq!(matches.len(), 1);
        let edge = matches[0];
        assert!(matches!(edge.format, LogOutputFormat::Text));
        assert_eq!(edge.file, "edge-grants.log");
        let filter = build_output_targets_filter(edge);
        for target in ["bcs_edge_grants", "bcs_directed_edges", "bcs_friend_relationships"] {
            assert!(filter.would_enable(target, &tracing::Level::INFO));
            for other in outputs.iter().filter(|o| o.name != "edge-grants") {
                assert!(!build_output_targets_filter(other).would_enable(target, &tracing::Level::INFO));
            }
        }
        let again = effective_outputs(&LoggingConfig { outputs, ..config });
        assert_eq!(again.iter().filter(|o| o.name == "edge-grants").count(), 1);
    }
}
