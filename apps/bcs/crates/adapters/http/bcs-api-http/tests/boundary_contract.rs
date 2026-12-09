use std::fs;
use std::path::{Path, PathBuf};

fn rust_files_under(directory: &Path, files: &mut Vec<PathBuf>) {
    for entry in fs::read_dir(directory).expect("read source directory") {
        let path = entry.expect("read source entry").path();
        if path.is_dir() {
            rust_files_under(&path, files);
        } else if path.extension().is_some_and(|extension| extension == "rs") {
            files.push(path);
        }
    }
}

fn manifest_declares_dependency(manifest: &str, dependency: &str) -> bool {
    manifest.lines().any(|line| {
        let line = line.trim_start();
        if line.starts_with('#') {
            return false;
        }
        line.split_once('=')
            .is_some_and(|(name, _)| name.trim().trim_matches('"') == dependency)
    })
}

#[test]
fn manifest_does_not_depend_on_legacy_or_concrete_bcs_crates() {
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let manifest =
        fs::read_to_string(manifest_dir.join("Cargo.toml")).expect("read adapter manifest");

    for forbidden in [
        "bcs-protocol",
        "bcs-http",
        "bcs-jwt",
        "bcs-group",
        "bcs-session",
        "bcs-friend", // Retired crate; keep forbidden.
        "bcs-bot",
        "bcs-relation",
        "bcs-app-bot",
        "bcs-app-group",
        "bcs-app-session",
        "bcs-app-invitation",
    ] {
        assert!(
            !manifest_declares_dependency(&manifest, forbidden),
            "versioned HTTP adapter must not depend on {forbidden}"
        );
    }
}

#[test]
fn production_bootstrap_composes_the_versioned_http_adapter_and_v1_facades() {
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let bootstrap_manifest =
        match fs::read_to_string(manifest_dir.join("../../../bootstrap/bcs/Cargo.toml")) {
            Ok(source) => source,
            Err(_) => panic!("read production bootstrap manifest"),
        };

    for dependency in [
        "bcs-api-http",
        "bcs-app-bot",
        "bcs-app-group",
        "bcs-app-session",
        "bcs-app-invitation",
    ] {
        assert!(
            manifest_declares_dependency(&bootstrap_manifest, dependency),
            "production bootstrap must compose {dependency}"
        );
    }
}

#[test]
fn production_sources_use_only_the_application_service_api_boundary() {
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut files = Vec::new();
    rust_files_under(&manifest_dir.join("src"), &mut files);

    let offenders = files
        .into_iter()
        .filter_map(|path| {
            let source = fs::read_to_string(&path).expect("read source file");
            let violates_boundary = source.contains("bcs_protocol")
                || source.contains("bcs_service_api::core")
                || source.contains("bcs_service_api::port")
                || source.lines().any(|line| {
                    line.trim_start().starts_with("use bcs_service_api::")
                        && !line.contains("application::")
                });
            violates_boundary.then_some(path)
        })
        .collect::<Vec<_>>();

    assert!(
        offenders.is_empty(),
        "HTTP adapter must call only bcs_service_api::application: {offenders:?}"
    );
}

#[test]
fn public_workspace_never_depends_on_internal_agentpass_implementation() {
    let workspace = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
    for file in ["Cargo.toml", "Cargo.lock"] {
        let source = fs::read_to_string(workspace.join(file)).expect("read public workspace metadata");
        for private_dependency in ["bcs-internal", "bcs-auth-agentpass", "agent-acm-sdk"] {
            assert!(!source.contains(private_dependency),
                "public workspace must not depend on {private_dependency}");
        }
    }
}

#[test]
fn versioned_a2a_is_owned_and_injected_by_v1_not_the_legacy_router() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let router = fs::read_to_string(root.join("src/v1/a2a/mod.rs")).unwrap();
    let legacy = fs::read_to_string(root.join("../bcs-http/src/router.rs")).unwrap();
    assert!(router.contains("/api/v1/collaboration/a2a/agents"));
    assert!(!legacy.contains("/api/v1/collaboration/a2a/"));
    let bootstrap = fs::read_to_string(root.join("../../../bootstrap/bcs/src/server/server_run.rs")).unwrap();
    assert!(bootstrap.contains("with_a2a_service"));
    assert!(bootstrap.contains("bcs_app_a2a_bot::v1::A2aApiService::new"));
}
