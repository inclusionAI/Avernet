//! Launcher engine availability: which Claude Code build the launcher
//! (`cfuse --cc …`) will actually run, resolved *before* spawn.
//!
//! The launcher only ships/uses its built-in (pinned) Claude Code build. When
//! that build is missing it prints "engine not installed" plus download
//! progress on **stdout**, and the init handshake
//! ([`super::claude_code`]) then sees a non-JSON first line and fails the turn
//! with a protocol error 30 s later — with nothing in `bridge.log` to explain
//! it. Probing first turns that silent timeout into either a working turn (a
//! newer, protocol-compatible build is installed) or an immediate
//! `engine_unavailable` failure naming the missing build.
//!
//! Degradation is deliberate: a launcher that does not answer
//! `builtin-engine-versions --json` (or a plain `claude` binary) is not
//! probed at all and keeps the pre-probe behavior.
//!
//! The probe costs one short subprocess, so a resolved outcome is cached per
//! process, keyed by the engine binary path + mtime + the engine tree + the
//! effective `CFUSE_CC_VERSION`: `run_turn` spawns on every turn and must not
//! pay for the probe twice. Failures are not cached — a build installed while
//! the bridge runs is picked up by the next turn.

use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use serde_json::Value;

/// Protocol gate: the init handshake and `system/init` handling accept only
/// Claude Code builds at or above this version, so an older installed build is
/// not usable even when the launcher can start it.
const MIN_CC_VERSION: (u64, u64, u64) = (2, 1, 199);
/// Bound on the version query; the probe must never delay a turn for long.
const PROBE_TIMEOUT: Duration = Duration::from_secs(5);
/// Launcher engine tree: one directory per installed Claude Code build.
const ENGINE_DIR: &str = ".codefuse/fuse/engine/bin/claude";
/// Launcher override: pins the build the launcher runs regardless of its
/// built-in version.
const VERSION_ENV: &str = "CFUSE_CC_VERSION";
/// Longest installed-version list rendered into an error message.
const MAX_REPORTED_VERSIONS: usize = 12;

/// Outcome of the pre-spawn probe.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum Probe {
    /// Not a launcher we know how to inspect (or the launcher could not report
    /// its built-in versions): spawn exactly as before.
    Skip,
    /// Spawn as usual, but tell the launcher which build to run when its
    /// default is not the one that answered the probe (`--engine-version`).
    Use { version: String, pin_on_argv: bool },
}

static CACHE: OnceLock<Mutex<std::collections::HashMap<String, Result<Probe, String>>>> =
    OnceLock::new();

/// Probe the Claude Code build behind `bin`, cached per process.
///
/// `Ok(Probe::Skip)` means "keep the pre-probe behavior"; `Err` is a
/// fail-fast `engine_unavailable` message (no usable build, so spawning would
/// only burn the handshake timeout).
///
/// Only the success has to be remembered: the per-turn spawn must not re-probe.
/// A failure is deliberately **not** cached, so installing the missing build
/// during this process's lifetime is picked up by the next turn instead of
/// repeating `engine_unavailable` until a restart.
pub(super) async fn probe(bin: &Path, env: &[(String, String)]) -> Result<Probe, String> {
    probe_in(bin, env, engine_dir(env).as_deref(), PROBE_TIMEOUT).await
}

/// Launcher engine tree: the `HOME` the engine is spawned with wins (the turn
/// env carries it), the bridge's own home is the fallback. `None` when neither
/// resolves, in which case no installed build can be listed.
fn engine_dir(env: &[(String, String)]) -> Option<PathBuf> {
    let home = env_value(env, "HOME").map(PathBuf::from).or_else(dirs::home_dir)?;
    Some(home.join(ENGINE_DIR))
}

/// [`probe`] with the engine tree and the version-query deadline injected, so a
/// test can point at a temporary tree and a cooperating launcher stub instead
/// of the developer's real installation.
async fn probe_in(
    bin: &Path,
    env: &[(String, String)],
    engine_dir: Option<&Path>,
    timeout: Duration,
) -> Result<Probe, String> {
    if !is_launcher(bin) {
        return Ok(Probe::Skip);
    }
    let override_version = env_value(env, VERSION_ENV);
    let key = cache_key(bin, engine_dir, override_version.as_deref());
    if let Some(cached) = cache()
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .get(&key)
    {
        return cached.clone();
    }
    let result = probe_fresh(bin, env, engine_dir, override_version.as_deref(), timeout).await;
    if result.is_ok() {
        cache()
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .insert(key, result.clone());
    }
    result
}

fn cache() -> &'static Mutex<std::collections::HashMap<String, Result<Probe, String>>> {
    CACHE.get_or_init(|| Mutex::new(std::collections::HashMap::new()))
}

/// Cache identity: the binary (path + mtime, so an upgraded launcher re-probes)
/// plus the engine tree and the effective version override, which decide the
/// answer on their own.
fn cache_key(bin: &Path, engine_dir: Option<&Path>, override_version: Option<&str>) -> String {
    let mtime = std::fs::metadata(bin)
        .and_then(|metadata| metadata.modified())
        .ok()
        .and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|age| age.as_nanos())
        .unwrap_or(0);
    let engine_dir = engine_dir.map(|dir| dir.display().to_string()).unwrap_or_default();
    format!("{}\u{1}{mtime}\u{1}{engine_dir}\u{1}{}", bin.display(), override_version.unwrap_or(""))
}

/// Only the launcher exposes these version facts; a plain engine binary is
/// left alone (probing it would just spawn it with an unknown argument).
fn is_launcher(bin: &Path) -> bool {
    bin.file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.to_ascii_lowercase().starts_with("cfuse"))
}

async fn probe_fresh(
    bin: &Path,
    env: &[(String, String)],
    engine_dir: Option<&Path>,
    override_version: Option<&str>,
    timeout: Duration,
) -> Result<Probe, String> {
    let Some(pinned) = builtin_cc_version(bin, env, timeout).await else {
        tracing::debug!(
            target: "bcs_bridge_core::engine",
            launcher = %bin.display(),
            "launcher did not report built-in engine versions; skipping the availability probe"
        );
        return Ok(Probe::Skip);
    };
    let installed = installed_cc_versions(engine_dir);
    let selected = select(&pinned, &installed, override_version);
    match &selected {
        Ok(Probe::Use { version, pin_on_argv }) => tracing::debug!(
            target: "bcs_bridge_core::engine",
            launcher = %bin.display(), pinned = %pinned, %version, pin_on_argv,
            "launcher engine resolved"
        ),
        Ok(Probe::Skip) => {}
        Err(error) => tracing::error!(
            target: "bcs_bridge_core::engine",
            launcher = %bin.display(), %pinned, error = %error,
            "no usable launcher engine build"
        ),
    }
    selected
}

/// Ask the launcher for the Claude Code build it ships with
/// (`builtin-engine-versions --json`, e.g. `{"cc":"2.1.199",…}`).
///
/// `None` means the launcher does not expose the fact (older build, foreign
/// binary, non-zero exit, malformed JSON): callers degrade to spawning blindly.
async fn builtin_cc_version(
    bin: &Path,
    env: &[(String, String)],
    timeout: Duration,
) -> Option<String> {
    let mut command = tokio::process::Command::new(bin);
    command
        .arg("builtin-engine-versions")
        .arg("--json")
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .kill_on_drop(true);
    for (key, value) in env {
        command.env(key, value);
    }
    let output = tokio::time::timeout(timeout, command.output()).await.ok()?.ok()?;
    if !output.status.success() {
        return None;
    }
    let value: Value = serde_json::from_slice(&output.stdout).ok()?;
    ["cc", "claude_code", "claude"]
        .iter()
        .find_map(|key| value.get(*key).and_then(Value::as_str))
        .map(|version| version.trim().to_owned())
        .filter(|version| !version.is_empty())
}

/// Installed Claude Code builds, as named in the launcher engine tree.
fn installed_cc_versions(engine_dir: Option<&Path>) -> Vec<String> {
    engine_dir.map(installed_in).unwrap_or_default()
}

fn installed_in(dir: &Path) -> Vec<String> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut versions: Vec<String> = entries
        .flatten()
        .filter_map(|entry| entry.file_name().to_str().map(str::to_owned))
        .filter(|name| !name.starts_with('.'))
        .filter(|name| parse_version(name).is_some())
        .collect();
    versions.sort_by_key(|name| parse_version(name));
    versions.dedup();
    versions
}

/// Choose the build to run: the launcher's own pinned build when it is
/// installed (zero behavior change), otherwise the newest installed build at or
/// above the protocol gate (pinned on the argv so the launcher cannot fall back
/// to the missing one). An explicit [`VERSION_ENV`] wins — the launcher already
/// honors it.
fn select(
    pinned: &str,
    installed: &[String],
    override_version: Option<&str>,
) -> Result<Probe, String> {
    let minimum = semver::Version::new(MIN_CC_VERSION.0, MIN_CC_VERSION.1, MIN_CC_VERSION.2);
    if let Some(raw) = override_version {
        let Some(version) = parse_version(raw) else {
            return Ok(Probe::Skip);
        };
        if version < minimum {
            return Err(unavailable(
                pinned,
                installed,
                &minimum,
                Some(format!("{VERSION_ENV}={raw} is below the protocol gate")),
            ));
        }
        return Ok(Probe::Use { version: version.to_string(), pin_on_argv: false });
    }
    if let Some(pinned_version) = parse_version(pinned)
        && installed.iter().any(|name| parse_version(name).as_ref() == Some(&pinned_version))
    {
        return Ok(Probe::Use { version: pinned_version.to_string(), pin_on_argv: false });
    }
    let best = installed
        .iter()
        .filter_map(|name| parse_version(name).map(|version| (version, name)))
        .filter(|(version, _)| *version >= minimum)
        .max_by(|(left, _), (right, _)| left.cmp(right));
    match best {
        Some((_, name)) => Ok(Probe::Use { version: name.clone(), pin_on_argv: true }),
        None => Err(unavailable(pinned, installed, &minimum, None)),
    }
}

fn unavailable(
    pinned: &str,
    installed: &[String],
    minimum: &semver::Version,
    note: Option<String>,
) -> String {
    let mut listed: Vec<&str> = installed.iter().take(MAX_REPORTED_VERSIONS).map(String::as_str).collect();
    if installed.len() > listed.len() {
        listed.push("…");
    }
    let installed = if listed.is_empty() { "none".to_owned() } else { listed.join(", ") };
    let note = note.map(|note| format!(" ({note})")).unwrap_or_default();
    format!(
        "engine_unavailable: missing Claude Code {pinned} (this protocol needs >= {minimum}); \
         installed: {installed}{note}; install it and retry — a failed probe is not cached"
    )
}

/// Parse a version from a directory/override label. Trailing build metadata or
/// a pre-release suffix is ignored: the gate is on the numeric version, and the
/// launcher tree names builds by version component.
fn parse_version(raw: &str) -> Option<semver::Version> {
    let raw = raw.trim();
    let candidate = raw.strip_prefix('v').unwrap_or(raw);
    let end = candidate
        .find(|ch: char| ch != '.' && !ch.is_ascii_digit())
        .unwrap_or(candidate.len());
    semver::Version::parse(&candidate[..end]).ok()
}

/// Effective value of `key`: the turn's execution env overrides the bridge's
/// own environment, matching how the engine is spawned.
fn env_value(env: &[(String, String)], key: &str) -> Option<String> {
    let value = env
        .iter()
        .find(|(name, _)| name == key)
        .map(|(_, value)| value.clone())
        .or_else(|| std::env::var(key).ok())?;
    let value = value.trim().to_owned();
    (!value.is_empty()).then_some(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(versions: &[&str]) -> Vec<String> {
        versions.iter().map(|version| (*version).to_owned()).collect()
    }

    #[test]
    fn parse_version_accepts_launcher_labels() {
        assert_eq!(parse_version("2.1.199"), Some(semver::Version::new(2, 1, 199)));
        assert_eq!(parse_version("v2.1.258"), Some(semver::Version::new(2, 1, 258)));
        assert_eq!(parse_version("2.1.199+build.1"), Some(semver::Version::new(2, 1, 199)));
        assert_eq!(parse_version("2.1.200-rc.1"), Some(semver::Version::new(2, 1, 200)));
        assert_eq!(parse_version("latest"), None);
        assert_eq!(parse_version("2.1"), None);
        assert_eq!(parse_version(""), None);
    }

    #[test]
    fn pinned_build_is_used_without_an_argv_pin() {
        assert_eq!(
            select("2.1.199", &names(&["2.1.199", "2.1.258"]), None),
            Ok(Probe::Use { version: "2.1.199".into(), pin_on_argv: false })
        );
    }

    #[test]
    fn newest_compatible_build_replaces_a_missing_pinned_build() {
        assert_eq!(
            select("2.1.199", &names(&["2.1.180", "2.1.258", "2.1.200"]), None),
            Ok(Probe::Use { version: "2.1.258".into(), pin_on_argv: true })
        );
    }

    #[test]
    fn builds_below_the_protocol_gate_are_not_usable() {
        let error = select("2.1.199", &names(&["2.1.180", "2.1.190"]), None).err().unwrap();
        assert!(error.starts_with("engine_unavailable: missing Claude Code 2.1.199"), "{error}");
        assert!(error.contains("installed: 2.1.180, 2.1.190"), "{error}");
        let error = select("2.1.199", &[], None).err().unwrap();
        assert!(error.contains("installed: none"), "{error}");
    }

    #[test]
    fn version_override_decides_the_build() {
        assert_eq!(
            select("2.1.199", &names(&["2.1.199"]), Some("2.1.258")),
            Ok(Probe::Use { version: "2.1.258".into(), pin_on_argv: false })
        );
        let error = select("2.1.199", &names(&["2.1.199"]), Some("2.1.190")).err().unwrap();
        assert!(error.contains("CFUSE_CC_VERSION=2.1.190"), "{error}");
        // An unparsable override leaves the decision to the launcher.
        assert_eq!(select("2.1.199", &names(&["2.1.199"]), Some("latest")), Ok(Probe::Skip));
    }

    #[test]
    fn engine_tree_lists_only_versioned_builds() {
        let dir = tempfile::tempdir().unwrap();
        for name in ["2.1.199", "2.1.199", "v2.1.258", "cache", ".keep"] {
            std::fs::create_dir_all(dir.path().join(name)).unwrap();
        }
        assert_eq!(installed_in(dir.path()), names(&["2.1.199", "v2.1.258"]));
        assert!(installed_in(&dir.path().join("missing")).is_empty());
    }

    #[tokio::test]
    async fn non_launcher_binaries_are_not_probed() {
        assert_eq!(probe(Path::new("/usr/bin/claude"), &[]).await, Ok(Probe::Skip));
        assert_eq!(probe(Path::new("/"), &[]).await, Ok(Probe::Skip));
    }

    #[test]
    fn is_launcher_matches_the_launcher_name_case_insensitively() {
        assert!(is_launcher(Path::new("/usr/local/bin/cfuse")));
        assert!(is_launcher(Path::new("/opt/bin/CFUSE")));
        assert!(is_launcher(Path::new("/opt/bin/Cfuse-cc")));
        assert!(is_launcher(Path::new("cfuse_cc")));
        assert!(!is_launcher(Path::new("/usr/local/bin/claude")));
        assert!(!is_launcher(Path::new("/usr/local/bin/pre-cfuse")));
        assert!(!is_launcher(Path::new(".")));
    }

    #[test]
    fn version_labels_ignore_a_v_prefix_and_a_suffix() {
        assert_eq!(parse_version("v2.1.293"), Some(semver::Version::new(2, 1, 293)));
        assert_eq!(parse_version("v2.1.293+meta"), Some(semver::Version::new(2, 1, 293)));
        assert_eq!(parse_version(" 2.1.293 "), Some(semver::Version::new(2, 1, 293)));
        assert_eq!(parse_version("vv2.1.293"), None);
        assert_eq!(parse_version("."), None);
    }

    #[test]
    fn version_override_is_read_from_the_turn_env_without_blank_values() {
        let pinned = [("CFUSE_CC_VERSION".to_owned(), " 2.1.293 ".to_owned())];
        assert_eq!(env_value(&pinned, VERSION_ENV).as_deref(), Some("2.1.293"));
        // A blank value in the turn env never falls back to the bridge's own
        // environment: it is simply no override.
        let blank = [("CFUSE_CC_VERSION".to_owned(), "   ".to_owned())];
        assert_eq!(env_value(&blank, VERSION_ENV), None);
        assert_eq!(env_value(&[], "BCS_UNSET_PROBE_KEY"), None);
    }

    #[test]
    fn a_long_installed_list_is_truncated_in_the_error() {
        let installed: Vec<String> = (0..14).map(|step| format!("2.1.{}", 199 + step)).collect();
        let error = select("2.1.199", &installed, Some("2.1.100")).err().unwrap();
        assert!(error.contains("2.1.210, …"), "{error}");
        assert!(!error.contains("2.1.211"), "list must stop at the cap: {error}");
        assert!(error.contains("(CFUSE_CC_VERSION=2.1.100 is below the protocol gate)"), "{error}");
    }

    /// Directory holding every launcher stub of this test process.
    #[cfg(unix)]
    fn stub_dir() -> &'static Path {
        static DIR: OnceLock<tempfile::TempDir> = OnceLock::new();
        DIR.get_or_init(|| tempfile::tempdir().unwrap()).path()
    }

    /// A launcher stub named `name` (so it passes [`is_launcher`]): `body` runs
    /// with `$1 = builtin-engine-versions`.
    ///
    /// The stub is created outside the test's own temp dir and executed once
    /// before the test relies on it: a file that was just written can fail
    /// `exec` with `ETXTBSY` while a concurrently forked test child still holds
    /// an inherited descriptor, and the probe would read that as "the launcher
    /// cannot report its versions". The warm-up is killed at once (the failure
    /// mode is decided by `exec`, not by the body), so a test whose stub records
    /// its invocations must drop that record before it asserts on it.
    #[cfg(unix)]
    fn launcher_stub(name: &str, body: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;

        let path = stub_dir().join(name);
        let staging = stub_dir().join(format!("{name}.staging"));
        std::fs::write(&staging, format!("#!/bin/sh\n{body}\n")).unwrap();
        std::fs::set_permissions(&staging, std::fs::Permissions::from_mode(0o755)).unwrap();
        std::fs::rename(&staging, &path).unwrap();
        for _ in 0..1000 {
            let warm_up = std::process::Command::new(&path)
                .arg("builtin-engine-versions")
                .stdin(std::process::Stdio::null())
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn();
            match warm_up {
                Ok(mut child) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return path;
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    panic!("launcher stub {} is missing: {error}", path.display())
                }
                Err(_) => std::thread::sleep(Duration::from_millis(2)),
            }
        }
        panic!("launcher stub stayed busy: {}", path.display());
    }

    /// An engine tree holding one directory per installed build. It is created
    /// even when empty so the probe sees "no build installed", not "no tree".
    #[cfg(unix)]
    fn engine_tree(dir: &Path, versions: &[&str]) -> PathBuf {
        let root = dir.join(ENGINE_DIR);
        std::fs::create_dir_all(&root).unwrap();
        for version in versions {
            std::fs::create_dir_all(root.join(version)).unwrap();
        }
        root
    }

    #[cfg(unix)]
    fn json_body(key: &str, version: &str) -> String {
        format!("echo '{{\"{key}\":\"{version}\"}}'")
    }

    #[test]
    fn the_engine_tree_follows_the_turn_home_before_the_bridge_home() {
        // The engine is spawned with the turn env, so its HOME decides.
        let turn_home = [("HOME".to_owned(), " /srv/agent ".to_owned())];
        assert_eq!(engine_dir(&turn_home), Some(PathBuf::from("/srv/agent").join(ENGINE_DIR)));
        // Otherwise the bridge's own home is the fallback (`None` if unset).
        assert_eq!(engine_dir(&[]), dirs::home_dir().map(|home| home.join(ENGINE_DIR)));
        // A blank HOME is no HOME at all, exactly like the version override.
        let blank = [("HOME".to_owned(), "   ".to_owned())];
        assert_eq!(engine_dir(&blank), dirs::home_dir().map(|home| home.join(ENGINE_DIR)));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_resolves_the_engine_tree_through_the_turn_home() {
        let dir = tempfile::tempdir().unwrap();
        let home = dir.path().join("home");
        let tree = home.join(ENGINE_DIR);
        std::fs::create_dir_all(tree.join("2.1.293")).unwrap();
        let bin = launcher_stub("cfuse-turn-home", &json_body("cc", "2.1.199"));
        let env = [("HOME".to_owned(), home.display().to_string())];
        // The pinned build is not installed under that home, the newer one is.
        assert_eq!(
            probe(&bin, &env).await,
            Ok(Probe::Use { version: "2.1.293".into(), pin_on_argv: true })
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_keeps_the_pinned_build_that_is_installed() {
        let dir = tempfile::tempdir().unwrap();
        let bin = launcher_stub("cfuse-pinned", &json_body("cc", "2.1.199"));
        let tree = engine_tree(dir.path(), &["2.1.199", "2.1.293"]);
        assert_eq!(
            probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await,
            Ok(Probe::Use { version: "2.1.199".into(), pin_on_argv: false })
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_pins_the_newest_compatible_build_the_launcher_lacks() {
        let dir = tempfile::tempdir().unwrap();
        let bin = launcher_stub("cfuse-newest", &json_body("cc", "2.1.199"));
        let tree = engine_tree(dir.path(), &["2.1.180", "2.1.293", "2.1.258"]);
        assert_eq!(
            probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await,
            Ok(Probe::Use { version: "2.1.293".into(), pin_on_argv: true })
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_reads_every_version_key_the_launcher_may_use() {
        for key in ["cc", "claude_code", "claude"] {
            let dir = tempfile::tempdir().unwrap();
            let bin = launcher_stub(&format!("cfuse-key-{key}"), &json_body(key, "2.1.293"));
            let tree = engine_tree(dir.path(), &["2.1.293"]);
            assert_eq!(
                probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await,
                Ok(Probe::Use { version: "2.1.293".into(), pin_on_argv: false }),
                "{key}"
            );
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_degrades_to_the_pre_probe_behavior_when_the_launcher_is_silent() {
        let dir = tempfile::tempdir().unwrap();
        let tree = engine_tree(dir.path(), &["2.1.199"]);
        for (step, body) in [
            "exit 3",
            "echo not-json",
            "echo '{}'",
            "echo '{\"cc\":\"\"}'",
            "echo '{\"cc\":\"   \"}'",
            "echo '{\"ccx\":\"2.1.199\"}'",
            "echo '{\"cc\":199}'",
        ].into_iter().enumerate() {
            let bin = launcher_stub(&format!("cfuse-silent-{step}"), body);
            assert_eq!(
                probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await,
                Ok(Probe::Skip),
                "{body}"
            );
        }
        // A launcher path that does not exist cannot be probed either.
        let missing = dir.path().join("cfuse-missing");
        assert_eq!(probe_in(&missing, &[], Some(&tree), PROBE_TIMEOUT).await, Ok(Probe::Skip));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_times_out_instead_of_waiting_for_a_launcher_that_never_answers() {
        let dir = tempfile::tempdir().unwrap();
        let bin = launcher_stub("cfuse-slow", "sleep 5");
        let tree = engine_tree(dir.path(), &["2.1.199"]);
        let started = std::time::Instant::now();
        assert_eq!(
            probe_in(&bin, &[], Some(&tree), Duration::from_millis(100)).await,
            Ok(Probe::Skip)
        );
        assert!(started.elapsed() < Duration::from_secs(2), "the probe must not block the turn");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_fails_fast_when_no_usable_build_is_installed() {
        let dir = tempfile::tempdir().unwrap();
        let bin = launcher_stub("cfuse-empty", &json_body("cc", "2.1.199"));
        let empty = engine_tree(dir.path(), &[]);
        let error = probe_in(&bin, &[], Some(&empty), PROBE_TIMEOUT).await.unwrap_err();
        assert!(error.starts_with("engine_unavailable: missing Claude Code 2.1.199"), "{error}");
        assert!(error.contains("installed: none"), "{error}");
        // An unresolvable engine tree is the same empty tree.
        let error = probe_in(&bin, &[], None, PROBE_TIMEOUT).await.unwrap_err();
        assert!(error.contains("installed: none"), "{error}");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_honors_the_turn_environment_override() {
        let dir = tempfile::tempdir().unwrap();
        let bin = launcher_stub("cfuse-override", &json_body("cc", "2.1.199"));
        let tree = engine_tree(dir.path(), &["2.1.199"]);
        let override_ok = [("CFUSE_CC_VERSION".to_owned(), "2.1.293".to_owned())];
        assert_eq!(
            probe_in(&bin, &override_ok, Some(&tree), PROBE_TIMEOUT).await,
            Ok(Probe::Use { version: "2.1.293".into(), pin_on_argv: false })
        );
        let override_low = [("CFUSE_CC_VERSION".to_owned(), "2.1.100".to_owned())];
        let error = probe_in(&bin, &override_low, Some(&tree), PROBE_TIMEOUT).await.unwrap_err();
        assert!(error.contains("CFUSE_CC_VERSION=2.1.100 is below the protocol gate"), "{error}");
        let override_junk = [("CFUSE_CC_VERSION".to_owned(), "latest".to_owned())];
        assert_eq!(
            probe_in(&bin, &override_junk, Some(&tree), PROBE_TIMEOUT).await,
            Ok(Probe::Skip)
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn probe_spawns_the_launcher_once_per_cache_key() {
        let dir = tempfile::tempdir().unwrap();
        let calls = dir.path().join("calls");
        let body = format!("echo call >> {}; echo '{{\"cc\":\"2.1.199\"}}'", calls.display());
        let bin = launcher_stub("cfuse-count", &body);
        // The warm-up already ran the stub once; start counting from the probe.
        let _ = std::fs::remove_file(&calls);
        let tree = engine_tree(dir.path(), &["2.1.199"]);
        for _ in 0..3 {
            assert_eq!(
                probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await,
                Ok(Probe::Use { version: "2.1.199".into(), pin_on_argv: false })
            );
        }
        let spawned = std::fs::read_to_string(&calls).unwrap();
        assert_eq!(spawned.lines().count(), 1, "the per-turn spawn must reuse the probe: {spawned}");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_failed_probe_is_re_probed_after_the_engine_is_installed() {
        let dir = tempfile::tempdir().unwrap();
        let bin = launcher_stub("cfuse-reprobe", &json_body("cc", "2.1.199"));
        let home = dir.path().join("home");
        std::fs::create_dir_all(home.join(ENGINE_DIR)).unwrap();
        let env = vec![("HOME".to_owned(), home.to_string_lossy().into_owned())];

        // Nothing installed yet: the probe fails and must not be cached, so the
        // same process re-probes once the engine appears.
        let error = probe(&bin, &env).await.err().unwrap();
        assert!(error.contains("installed: none"), "{error}");
        std::fs::create_dir_all(home.join(ENGINE_DIR).join("2.1.199")).unwrap();
        assert_eq!(
            probe(&bin, &env).await,
            Ok(Probe::Use { version: "2.1.199".into(), pin_on_argv: false })
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_failed_probe_is_retried_so_a_late_install_is_picked_up() {
        let dir = tempfile::tempdir().unwrap();
        let calls = dir.path().join("calls");
        let body = format!("echo call >> {}; echo '{{\"cc\":\"2.1.199\"}}'", calls.display());
        let bin = launcher_stub("cfuse-late", &body);
        let _ = std::fs::remove_file(&calls);
        let tree = engine_tree(dir.path(), &[]);
        let error = probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await.unwrap_err();
        assert!(error.contains("installed: none"), "{error}");
        // The build is installed while the process lives: the same cache key
        // must probe again rather than repeat the stale failure.
        std::fs::create_dir_all(tree.join("2.1.199")).unwrap();
        assert_eq!(
            probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await,
            Ok(Probe::Use { version: "2.1.199".into(), pin_on_argv: false })
        );
        // Two probes ran; the successful one is cached afterwards.
        assert_eq!(std::fs::read_to_string(&calls).unwrap().lines().count(), 2);
        assert!(probe_in(&bin, &[], Some(&tree), PROBE_TIMEOUT).await.is_ok());
        assert_eq!(std::fs::read_to_string(&calls).unwrap().lines().count(), 2);
    }
}
