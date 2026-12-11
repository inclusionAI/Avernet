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
//! The probe costs one short subprocess, so its outcome is cached per process,
//! keyed by the engine binary path + mtime + the effective `CFUSE_CC_VERSION`:
//! `run_turn` spawns on every turn and must not pay for the probe twice.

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
pub(super) async fn probe(bin: &Path, env: &[(String, String)]) -> Result<Probe, String> {
    if !is_launcher(bin) {
        return Ok(Probe::Skip);
    }
    let override_version = env_value(env, VERSION_ENV);
    let key = cache_key(bin, override_version.as_deref());
    if let Some(cached) = cache()
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .get(&key)
    {
        return cached.clone();
    }
    let result = probe_fresh(bin, env, override_version.as_deref()).await;
    // Only a resolved outcome is cached: the missing build can be installed
    // while this process keeps running, and a cached failure would outlive its
    // cause — every later turn would keep reporting `engine_unavailable` until
    // the bridge was restarted.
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
/// plus the effective version override, which decides the answer on its own.
fn cache_key(bin: &Path, override_version: Option<&str>) -> String {
    let mtime = std::fs::metadata(bin)
        .and_then(|metadata| metadata.modified())
        .ok()
        .and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|age| age.as_nanos())
        .unwrap_or(0);
    format!("{}\u{1}{mtime}\u{1}{}", bin.display(), override_version.unwrap_or(""))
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
    override_version: Option<&str>,
) -> Result<Probe, String> {
    let Some(pinned) = builtin_cc_version(bin, env).await else {
        tracing::debug!(
            target: "bcs_bridge_core::engine",
            launcher = %bin.display(),
            "launcher did not report built-in engine versions; skipping the availability probe"
        );
        return Ok(Probe::Skip);
    };
    let installed = installed_cc_versions(env);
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
async fn builtin_cc_version(bin: &Path, env: &[(String, String)]) -> Option<String> {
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
    let output = tokio::time::timeout(PROBE_TIMEOUT, command.output()).await.ok()?.ok()?;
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
///
/// The tree lives under `$HOME`, and the launcher runs with the turn's env, so
/// the turn override wins over this process's own home — otherwise a turn that
/// pins `HOME` would be judged against a different tree than it runs with.
fn installed_cc_versions(env: &[(String, String)]) -> Vec<String> {
    env_value(env, "HOME")
        .map(PathBuf::from)
        .or_else(dirs::home_dir)
        .map(|home| installed_in(&home.join(ENGINE_DIR)))
        .unwrap_or_default()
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
    async fn a_failed_probe_is_re_probed_after_the_engine_is_installed() {
        use std::os::unix::fs::PermissionsExt;

        let dir = tempfile::tempdir().unwrap();
        let bin = dir.path().join("cfuse-fake");
        std::fs::write(&bin, "#!/bin/sh\nprintf '{\"cc\":\"2.1.199\"}'\n").unwrap();
        std::fs::set_permissions(&bin, std::fs::Permissions::from_mode(0o755)).unwrap();
        let home = dir.path().join("home");
        std::fs::create_dir_all(&home).unwrap();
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

    #[tokio::test]
    async fn non_launcher_binaries_are_not_probed() {
        assert_eq!(probe(Path::new("/usr/bin/claude"), &[]).await, Ok(Probe::Skip));
    }
}
