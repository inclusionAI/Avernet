"""Engine-neutral file-count Service API, independent of mutable file services."""
from typing import Protocol

from engine.community.core.file.models import CountFilesResult
from engine.community.kernel.file_count import FileCountPolicy


class FileCountService(Protocol):
    async def count_files(
        self, path: str, policy: FileCountPolicy | None = None, *, timeout_seconds: float = 2.0,
    ) -> CountFilesResult:
        """Count logical regular-file entries under configured runtime roots.

        Local Skills are included in total and reported as skills_local_file_count.
        Relative paths use the canonical engine root, never a guessed cwd.
        A deadline returns committed partial progress with complete=false/timed_out=true.
        Other failures raise FileCountError; cancellation reaps the worker.
        """
        ...
