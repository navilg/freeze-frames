"""Recursive discovery and safe output handling."""

import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from motion_photos import read_motion_photo


def print_progress(completed: int, total: int, action: str) -> None:
    print(
        f"\r{completed}/{total} files {action}",
        end="\n" if completed == total else "",
        flush=True,
    )


def file_version(path: Path) -> tuple[int, int, int, int, int]:
    """Identify changes made to a photo since it was listed."""
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def scan_photos(
    source: Path, excluded: Path | None, concurrency: int = 1
) -> tuple[list[tuple[Path, tuple[int, int, int, int, int]]], int]:
    """Collect motion photos without following links or scanning the output."""
    candidates_by_index = {}
    errors = 0

    def report_error(error: OSError) -> None:
        nonlocal errors
        print(f"Scan error: {error}", file=sys.stderr)
        errors += 1

    if source.is_file():
        paths = [source]
    else:
        paths = []
        for directory, folders, filenames in os.walk(source, onerror=report_error):
            parent = Path(directory)
            folders[:] = sorted(
                name for name in folders
                if not (parent / name).is_symlink()
                and (parent / name).resolve() != excluded
            )
            paths.extend(parent / name for name in sorted(filenames))

    def inspect_photo(path: Path):
        try:
            if path.is_symlink() or path.resolve() == excluded:
                return None, None
            if not path.is_file():
                return None, None
            version = file_version(path)
            if read_motion_photo(path) is not None:
                if version != file_version(path):
                    raise ValueError("Photo changed during scanning; scan again.")
                return (path, version), None
            return None, None
        except (OSError, ValueError) as error:
            return None, f"Skipping {path}: {error}"

    print_progress(0, len(paths), "scanned")
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        try:
            futures = {
                executor.submit(inspect_photo, path): index
                for index, path in enumerate(paths)
            }
            for completed, future in enumerate(as_completed(futures), 1):
                candidate, error = future.result()
                if candidate is not None:
                    candidates_by_index[futures[future]] = candidate
                if error is not None:
                    print(flush=True)
                    print(error, file=sys.stderr, flush=True)
                    errors += 1
                print_progress(completed, len(paths), "scanned")
        except KeyboardInterrupt:
            executor.shutdown(wait=True, cancel_futures=True)
            raise
    candidates = [candidates_by_index[index] for index in sorted(candidates_by_index)]
    return candidates, errors


def output_path(source: Path, photo: Path, output: Path, output_is_file: bool) -> Path:
    if output_is_file:
        return output
    relative = Path(photo.name) if source.is_file() else photo.relative_to(source)
    return output / relative


def save_photo(
    source: Path,
    destination: Path,
    content: bytes,
    version: tuple[int, int, int, int, int],
    overwrite: bool,
) -> None:
    """Publish a complete file atomically, never clobbering an existing copy."""
    if file_version(source) != version:
        raise ValueError("Photo changed after scanning; scan again.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".freeze-frames-", delete=False
        ) as photo:
            temporary = Path(photo.name)
            photo.write(content)
            photo.flush()
            os.fsync(photo.fileno())
        shutil.copystat(source, temporary)
        if file_version(source) != version:
            raise ValueError("Photo changed while processing; scan again.")
        if overwrite:
            os.replace(temporary, destination)
        else:
            # Unlike replace(), link() fails if another process created the output.
            os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
