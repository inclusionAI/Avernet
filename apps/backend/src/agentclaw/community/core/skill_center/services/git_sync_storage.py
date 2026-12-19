"""Bootstrap/archive and object-storage IO used by GitSync."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import requests

from agentclaw.community.log import get_logger

logger = get_logger()
_RETAINED_SKILLS_DIR = ".retained-skills"

# Retry policy for OSS put_file / put_object when the remote end resets the
# connection (RemoteDisconnected, ConnectionError, timeout, etc.).  The
# storage plugin swallows transport errors and returns False, so callers
# must implement their own retry.
_OSS_PUT_MAX_RETRIES = 3
_OSS_PUT_BACKOFF_BASE = 2.0  # seconds; exponential: 2, 4, 8 for 3 retries


def _rsync_path_pattern(relative: Path) -> str:
    path = relative.as_posix()
    # rsync interprets backslash escapes only when a wildcard is present.
    if any(char in path for char in "*?["):
        path = "".join("\\" + char if char in "\\*?[]" else char for char in path)
    return f"/{path}"


class GitSyncStorageIO:
    async def _check_zip_exists(self) -> bool:
        """Check if archive zip exists on NAS."""
        return await self._run_sync(self._sync_check_zip_exists)

    def _sync_check_zip_exists(self) -> bool:
        return self.config.archive_zip.exists()

    async def _download_and_extract_zip(self):
        """Download zip from NAS and extract to local bare repo."""
        return await self._run_sync(self._sync_download_and_extract_zip)

    def _sync_download_and_extract_zip(self):
        zip_path = self.config.archive_zip
        # Use home directory instead of /tmp (permission issues)
        tmp_zip = Path.home() / "aiworkbench_bootstrap.tar.gz"
        target_dir = self.config.local_bare_repo

        # Copy tar to local tmp (rsync preserves modification time)
        logger.info(f"[GitSyncService] Downloading {zip_path} to {tmp_zip}")
        result = subprocess.run(
            ["rsync", "-av", str(zip_path), str(tmp_zip)],
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Failed to download archive: {result.stderr}")

        # Extract with tar (standard Linux tool)
        logger.info(f"[GitSyncService] Extracting {tmp_zip} to {target_dir}")
        target_dir.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["tar", "-xzf", str(tmp_zip), "-C", str(target_dir)],
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Failed to extract archive: {result.stderr}")

        # Cleanup
        tmp_zip.unlink(missing_ok=True)
        logger.info(f"[GitSyncService] Bootstrap from tar complete: {target_dir}")

    async def _clone_bare_repo(self):
        """Clone repository as bare."""
        return await self._run_sync(self._sync_clone_bare_repo)

    def _sync_clone_bare_repo(self):
        target = self.config.local_bare_repo
        target.parent.mkdir(parents=True, exist_ok=True)

        logger.info(f"[GitSyncService] Cloning {self._repo_url} to {target}")
        result = subprocess.run(
            ["git", "clone", "--bare", "--branch", self.config.branch,
             self._repo_url, str(target)],
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Git clone failed: {result.stderr}")

        logger.info(f"[GitSyncService] Bare clone complete: {target}")

    async def _download_from_oss_and_extract(self):
        """Download tar.gz from OSS and extract to local bare repo (fallback)."""
        return await self._run_sync(self._sync_download_from_oss_and_extract)

    def _sync_download_from_oss_and_extract(self):
        if self._oss_storage is None:
            raise RuntimeError("OSS storage not configured, cannot fallback")

        oss_path = self.config.oss_archive_path
        target_dir = self.config.local_bare_repo
        if target_dir.exists():
            raise RuntimeError(
                f"OSS fallback target already exists at {target_dir}; "
                "refusing to overwrite"
            )

        # Get presigned download URL
        url = self._oss_storage.sign_url(oss_path, expires=3600)
        if not url:
            raise RuntimeError(f"Failed to sign URL for {oss_path}")

        tmp_zip = Path.home() / f"aiworkbench_fallback_{os.getpid()}.tar.gz"

        try:
            # Download via HTTP
            logger.info(f"[GitSyncService] Fallback: downloading tar from OSS: {oss_path}")
            resp = requests.get(url, timeout=300, stream=True)
            resp.raise_for_status()
            with tmp_zip.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)

            # Extract
            logger.info(f"[GitSyncService] Fallback: extracting {tmp_zip} to {target_dir}")
            target_dir.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(
                ["tar", "-xzf", str(tmp_zip), "-C", str(target_dir)],
                capture_output=True,
                text=True
            )
            if result.returncode != 0:
                raise RuntimeError(f"Failed to extract archive: {result.stderr}")

            # Validate the extracted directory is a valid bare repo
            head_file = target_dir / "HEAD"
            if not head_file.exists():
                raise RuntimeError(f"Extracted archive is not a valid bare repo: {target_dir}")

            result = subprocess.run(
                ["git", "fsck", "--full"],
                cwd=target_dir,
                capture_output=True,
                text=True
            )
            if result.returncode != 0:
                raise RuntimeError(f"Git fsck failed on extracted archive: {result.stderr}")

            logger.info(f"[GitSyncService] Fallback: bootstrap from OSS tar complete: {target_dir}")
        finally:
            tmp_zip.unlink(missing_ok=True)

    async def _try_create_zip_for_others(self):
        """First service creates zip for cluster (best effort)."""
        try:
            cache = self._cache_plugin
            lock_key = "create_aiworkbench_zip"
            lock_value = cache.acquire_lock(lock_key, ttl=600)

            if not lock_value:
                logger.info("[GitSyncService] Zip creation: lock held by other service")
                return

            try:
                # Double check
                if not self.config.archive_zip.exists():
                    logger.info("[GitSyncService] Creating aiworkbench.tar.gz for cluster...")
                    await self._create_and_upload_zip()
                    logger.info("[GitSyncService] Tar created and uploaded")
            finally:
                cache.release_lock(lock_key, lock_value)

        except Exception as e:
            logger.warning(f"[GitSyncService] Tar creation best-effort failed: {e}")

    async def _create_and_upload_zip(self):
        """Create zip from local bare repo and upload to NAS."""
        return await self._run_sync(self._sync_create_and_upload_zip)

    def _sync_create_and_upload_zip(self):
        bare_dir = self.config.local_bare_repo
        # Use home directory instead of /tmp (permission issues)
        tar_output = Path.home() / f"aiworkbench_{os.getpid()}.tar.gz"
        nas_path = self.config.archive_zip

        # Create tar.gz (using standard Linux tar)
        logger.info(f"[GitSyncService] Creating tar.gz {bare_dir} to {tar_output}")
        result = subprocess.run(
            ["tar", "-czf", str(tar_output), "."],
            cwd=bare_dir,
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Tar creation failed: {result.stderr}")

        # Upload to NAS/OSS
        logger.info(f"[GitSyncService] Uploading tar.gz to {nas_path}")
        result = subprocess.run(
            ["rsync", "-av", "--inplace", str(tar_output), str(nas_path)],
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Tar upload failed: {result.stderr}")

        # Cleanup
        tar_output.unlink(missing_ok=True)

    # ==========================================================================
    # Sync - Periodic synchronization
    # ==========================================================================

    def _sync_publish_skills_repo(
        self, retained_paths: list[str], discovered_git_paths: set[str]
    ) -> None:
        source_dir = self.config.skills_target
        shared_dir = self.config.skills_oss.resolve()
        retained = []
        for git_path in retained_paths:
            relative = Path(git_path.removeprefix("git://"))
            if not relative.parts or relative.is_absolute() or ".." in relative.parts:
                logger.warning("[GitSyncService] Invalid retained skill path: %s", relative)
                continue
            cache_key = hashlib.sha256(git_path.encode()).hexdigest()
            cached = shared_dir / _RETAINED_SKILLS_DIR / cache_key
            if (cached / "package").resolve() != cached / "package":
                raise RuntimeError(f"Invalid retained package storage: {relative}")
            complete = (cached / ".complete").is_file()
            previous = cached / "package" if complete else shared_dir / relative
            previous = previous.resolve()
            if previous == shared_dir or not previous.is_relative_to(shared_dir):
                logger.warning("[GitSyncService] Retained skill escapes shared storage: %s", relative)
                continue
            if (previous / "SKILL.md").is_file():
                retained.append((relative, cached, previous, complete))

        if not retained:
            self._sync_publish_snapshot(source_dir, retained=False)
            return

        # Keep the Git checkout clean so later scans can still detect missing
        # sources. Both delivery formats must include the same retained packages.
        with tempfile.TemporaryDirectory(prefix="skills-publish-") as staging:
            snapshot = Path(staging).resolve() / "skills-repo"
            shutil.copytree(
                source_dir,
                snapshot,
                symlinks=True,
                ignore=lambda directory, _: [_RETAINED_SKILLS_DIR]
                if Path(directory) == source_dir else [],
            )
            cache = snapshot / _RETAINED_SKILLS_DIR
            cache.mkdir()
            git_skill_dirs = {Path(path.removeprefix("git://")) for path in discovered_git_paths}
            for relative, cached, previous, complete in sorted(retained):
                # Pin the last good package separately from the merged tree.
                # Otherwise the next sync can restore an outdated Git subskill.
                staged = cache / cached.name
                original = staged / "package"
                shutil.copytree(previous, original, symlinks=True)
                if not complete:
                    # Seed and verify completion before the merged tree becomes
                    # visible. A retry discards any incomplete prior pin.
                    package = cached / "package"
                    package.mkdir(parents=True, exist_ok=True)
                    self._rsync_subtree(
                        original, package, strict=True, options=("--delete", "--ignore-times")
                    )
                    (cached / ".complete").touch()
                (staged / ".complete").touch()
                ancestor_paths = (relative, *relative.parents)
                if not git_skill_dirs.isdisjoint(ancestor_paths):
                    logger.warning(
                        "[GitSyncService] Retained package kept in snapshot only to preserve current Git package: %s",
                        relative,
                    )
                    continue
                children = {
                    path.relative_to(relative)
                    for path in git_skill_dirs
                    if path != relative and path.is_relative_to(relative)
                }
                if any(
                    (snapshot / prefix).is_symlink()
                    and any(path.is_relative_to(prefix) for path in git_skill_dirs)
                    for prefix in ancestor_paths
                ):
                    logger.warning(
                        "[GitSyncService] Retained package kept in snapshot only to preserve Git symlink: %s",
                        relative,
                    )
                    continue
                self._restore_retained_package(snapshot, relative, original, children)
            self._sync_publish_snapshot(snapshot, retained=True)

    def _restore_retained_package(
        self, snapshot: Path, relative: Path, previous: Path, git_children: set[Path]
    ) -> None:
        # Current Git packages own their entire subtree, including when the
        # retained package had a file or symlink at an ancestor directory.
        parent = snapshot
        for part in relative.parts[:-1]:
            parent /= part
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                logger.warning("[GitSyncService] Retained skill replaces colliding path: %s", relative)
                parent.unlink()
            parent.mkdir(exist_ok=True)
        destination = parent / relative.name
        if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
            destination.unlink()
        destination.mkdir(exist_ok=True)

        filters = [f"--exclude={_rsync_path_pattern(child)}" for child in sorted(git_children)]
        child_ancestors = {ancestor for child in git_children for ancestor in child.parents if ancestor.parts}
        for ancestor in sorted(child_ancestors):
            pattern = _rsync_path_pattern(ancestor)
            if not (destination / ancestor).is_symlink():
                filters.append(f"--include={pattern}/")
            filters.append(f"--exclude={pattern}")
        self._rsync_subtree(
            previous, destination, strict=True, options=("--force", "--ignore-times", *filters)
        )

    def _sync_publish_snapshot(self, source_dir: Path, *, retained: bool) -> None:
        self._sync_upload_skills_repo_to_oss(source_dir)
        self._sync_refresh_meta_to_oss()

        for subtree in self.config.subtrees:
            name = subtree["name"]
            oss_dir = subtree.get("oss_dir")
            if not oss_dir:
                continue
            if name == "skills":
                oss_dir.mkdir(parents=True, exist_ok=True)
                retained_cache = oss_dir / _RETAINED_SKILLS_DIR
                clearing_retained = (
                    not retained and retained_cache.is_dir() and not retained_cache.is_symlink()
                )
                options = ("--delete",)
                if clearing_retained:
                    # Keep the cache until the copy succeeds so retries still verify bytes.
                    options += (f"--exclude=/{_RETAINED_SKILLS_DIR}",)
                elif not retained:
                    options += (f"--filter=H /{_RETAINED_SKILLS_DIR}",)
                # Bytes can change without a size or mtime change when entering,
                # updating, or leaving a retained snapshot.
                if retained or clearing_retained:
                    options += ("--checksum",)
                self._rsync_subtree(source_dir, oss_dir, strict=True, options=options)
                if clearing_retained:
                    shutil.rmtree(retained_cache)
                logger.info("[GitSyncService] OSS sync complete: %s", name)
                continue
            try:
                oss_dir.mkdir(parents=True, exist_ok=True)
                self._rsync_subtree(subtree["target_dir"], oss_dir, strict=False)
            except (OSError, RuntimeError) as exc:
                logger.warning("[GitSyncService] OSS sync failed for %s: %s", name, exc)

    @staticmethod
    def _rsync_subtree(
        source: Path, destination: Path, *, strict: bool, options: tuple[str, ...] = ("--delete",)
    ) -> None:
        result = subprocess.run(
            ["rsync", "-rltD", *options,
             "--exclude=.git", "--exclude=.gitignore", "--exclude=.fuse_hidden*",
             "--exclude=.*.*.*", str(source) + "/", str(destination) + "/"],
            capture_output=True,
        )
        if result.returncode == 24 and not strict:
            logger.warning("[GitSyncService] Agent files vanished during OSS sync (rsync 24)")
            return
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))

    def _sync_upload_skills_repo_to_oss(self, source_dir: Path) -> None:
        if self._oss_storage is None:
            raise RuntimeError(
                "Skills-repo OSS upload failed: oss_storage plugin not configured"
            )

        if not source_dir.exists():
            raise RuntimeError(f"Skills target directory does not exist: {source_dir}")
        tar_output = Path.home() / f"aiworkbench_{os.getpid()}.tar.gz"

        try:
            # Create tar.gz from skills working directory (not bare repo)
            logger.info(f"[GitSyncService] Creating tar.gz {source_dir} to {tar_output}")
            # text=False: skills-repo 含非 UTF-8 文件名时 tar 会把警告写 stderr，
            # text=True 会在 stdout/stderr 解码处抛 UnicodeDecodeError → 误判 clone 失败。
            # 用 bytes 捕获，仅出错时 replace 解码报错信息。
            result = subprocess.run(
                ["tar", "-czf", str(tar_output), "--exclude", f"./{_RETAINED_SKILLS_DIR}", "."],
                cwd=source_dir,
                capture_output=True,
            )
            if result.returncode != 0:
                err = result.stderr.decode("utf-8", errors="replace")
                raise RuntimeError(f"Tar creation failed: {err}")

            # Upload to OSS (for VM download) with retry on transient failures.
            # RemoteDisconnected / ConnectionError are swallowed by the storage
            # plugin (returns False), so the caller retries here.
            oss_path = self.config.oss_archive_path
            last_err: str | None = None
            for attempt in range(1 + _OSS_PUT_MAX_RETRIES):
                logger.info(
                    "[GitSyncService] Uploading tar.gz to OSS: %s (attempt %d/%d)",
                    oss_path, attempt + 1, 1 + _OSS_PUT_MAX_RETRIES,
                )
                ok = self._oss_storage.put_file(oss_path, str(tar_output))
                if ok:
                    logger.info("[GitSyncService] OSS upload complete: %s", oss_path)
                    break
                last_err = f"OSS put_file returned False for {oss_path}"
                if attempt < _OSS_PUT_MAX_RETRIES:
                    backoff = _OSS_PUT_BACKOFF_BASE ** (attempt + 1)
                    logger.warning(
                        "[GitSyncService] OSS upload attempt %d/%d failed; "
                        "retrying in %.1fs",
                        attempt + 1, 1 + _OSS_PUT_MAX_RETRIES, backoff,
                    )
                    time.sleep(backoff)
            else:
                raise RuntimeError(
                    f"OSS upload failed after {1 + _OSS_PUT_MAX_RETRIES} "
                    f"attempts: {last_err}"
                )
        finally:
            tar_output.unlink(missing_ok=True)

    def _sync_refresh_meta_to_oss(self) -> None:
        """Refresh the meta JSON with a new presigned URL.

        Called on every sync cycle so the presigned URL in the meta file
        never expires, even when the skills-repo tar.gz itself hasn't changed.

        Raises:
            RuntimeError: If meta JSON upload or ACL setting fails.
        """
        if self._oss_storage is None:
            raise RuntimeError(
                "Meta refresh failed: oss_storage plugin not configured"
            )

        oss_path = self.config.oss_archive_path
        meta_etag = self._oss_storage.get_etag(oss_path)
        if meta_etag is None:
            raise RuntimeError(
                f"Meta refresh failed: tar.gz not yet uploaded ({oss_path})"
            )

        meta_url = self._oss_storage.sign_url(oss_path, expires=7200)
        # sign_url returns an internal endpoint; rewrite to the office-network
        # endpoint so desktop VMs can download without VPN.
        from agentclaw.community.core.skill_center.services.git_sync import _rewrite_presigned_url_to_office
        meta_url = _rewrite_presigned_url_to_office(
            meta_url, self.config.office_oss_endpoint
        )
        meta_content = {
            "url": meta_url,
            "etag": meta_etag,
            "oss_path": oss_path,
            "available": True,
        }
        meta_oss_path = self.config.oss_meta_path
        logger.info(f"[GitSyncService] Refreshing meta JSON: {meta_oss_path}")
        meta_ok = self._oss_storage.put_object(
            meta_oss_path, json.dumps(meta_content, ensure_ascii=False)
        )
        if not meta_ok:
            raise RuntimeError(f"Meta JSON upload failed: {meta_oss_path}")

        acl_ok = self._oss_storage.set_object_acl(meta_oss_path, "public-read")
        if not acl_ok:
            raise RuntimeError(
                f"Meta JSON ACL set to public-read failed: {meta_oss_path}"
            )

        logger.info(
            f"[GitSyncService] Meta JSON refreshed: {meta_oss_path} "
            f"url={meta_url[:120]}... etag={meta_etag}"
        )
