"""Command-line entry point for lossless JPEG motion-photo removal."""

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from file_operations import file_version, output_path, print_progress, save_photo, scan_photos
from motion_photos import read_motion_photo
from photo_list import create_photo_pager


PAGE_SIZE = 20
OVERWRITE_WARNING = (
    "Original photos will be overwritten and cannot be recovered if not backed up"
)


def parse_boolean(value: str) -> bool:
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise argparse.ArgumentTypeError("Use true or false.")


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    cpu_count = os.cpu_count() or 1
    parser = argparse.ArgumentParser(
        description="Remove appended video from JPEG motion photos without re-encoding."
    )
    parser.add_argument(
        "--input", type=Path, default=Path.cwd(), help="Photo or directory (default: cwd)."
    )
    parser.add_argument(
        "--output", type=Path,
        help="Output directory or .jpg/.jpeg filename (default: INPUT/output/freeze-frames).",
    )
    parser.add_argument(
        "--overwrite-photos", type=parse_boolean, nargs="?", const=True, default=False,
        metavar="{true,false}", help="Replace originals instead of creating output copies.",
    )
    parser.add_argument(
        "--concurrency", type=int, default=max(1, cpu_count // 2),
        help=f"Workers for scanning and processing (default: %(default)s; maximum: {cpu_count}).",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.concurrency <= cpu_count:
        parser.error(f"--concurrency must be between 1 and {cpu_count}.")
    return args


def get_locations(args: argparse.Namespace) -> tuple[Path, Path, bool]:
    source = args.input.expanduser().resolve()
    if not source.is_file() and not source.is_dir():
        raise ValueError(f"Input is not a file or directory: {source}")
    base = source.parent if source.is_file() else source
    output = (
        args.output.expanduser().absolute()
        if args.output is not None else base / "output" / "freeze-frames"
    )
    output_is_file = not output.is_dir() and (
        output.is_file() or output.suffix.lower() in (".jpg", ".jpeg")
    )
    if not args.overwrite_photos:
        if output.is_symlink():
            raise ValueError("Output must not be a symbolic link.")
        if output.resolve() == source or (
            source.is_dir() and source.is_relative_to(output.resolve())
        ):
            raise ValueError("Output must not be the input or an ancestor of it.")
        if output_is_file and output.suffix.lower() not in (".jpg", ".jpeg"):
            raise ValueError("An output photo must have a .jpg or .jpeg extension.")
    return source, output, output_is_file


def display_photos(photos: list[Path]) -> bool:
    header = f"Found {len(photos)} motion photo(s):"
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if interactive:
        return create_photo_pager(photos).run()
    print(header)
    for start in range(0, len(photos), PAGE_SIZE):
        page = photos[start:start + PAGE_SIZE]
        print(f"\nPage {start // PAGE_SIZE + 1}")
        for number, path in enumerate(page, start + 1):
            print(f"  {number}. {path}")
        if start + PAGE_SIZE < len(photos):
            if input("Enter for next page, or q to cancel: ").strip().lower() == "q":
                return False
    return True


def confirm_photos(photos: list[Path], overwrite: bool) -> bool:
    if not display_photos(photos):
        return False
    if overwrite:
        print(f"\n{OVERWRITE_WARNING}")
    return input("\nProcess these photos? [y/N]: ").strip().lower() in ("y", "yes")


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    try:
        source, output, output_is_file = get_locations(args)
        if args.overwrite_photos and args.output is not None:
            print("--output is ignored because --overwrite-photos is enabled.")
        print(f"Scanning for JPEG motion photos with {args.concurrency} worker(s)...")
        excluded = None if args.overwrite_photos else output.resolve()
        candidates, scan_errors = scan_photos(source, excluded, args.concurrency)
        if not candidates:
            print("No supported motion photos found.")
            return 1 if scan_errors else 0
        if output_is_file and not args.overwrite_photos and len(candidates) != 1:
            raise ValueError("A single output filename requires exactly one motion photo.")

        jobs = []
        for photo, version in candidates:
            destination = (
                photo if args.overwrite_photos
                else output_path(source, photo, output, output_is_file)
            )
            if not args.overwrite_photos and destination.exists():
                raise ValueError(f"Output already exists; choose another output: {destination}")
            jobs.append((photo, destination, version))
        if not args.overwrite_photos:
            print(f"Output: {output}")
        if not confirm_photos([photo for photo, _ in candidates], args.overwrite_photos):
            print("Cancelled. No photos were changed.")
            return 0

        def process_photo(job) -> str | None:
            photo, destination, version = job
            try:
                if file_version(photo) != version:
                    raise ValueError("Photo changed after scanning; scan again.")
                content = read_motion_photo(photo)
                if content is None:
                    raise ValueError("Photo no longer contains a supported embedded video.")
                save_photo(photo, destination, content, version, args.overwrite_photos)
                return None
            except (OSError, ValueError) as error:
                return f"Failed {photo}: {error}"

        processed = 0
        errors = scan_errors
        print_progress(0, len(jobs), "processed")
        with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
            try:
                futures = [executor.submit(process_photo, job) for job in jobs]
                for completed, future in enumerate(as_completed(futures), 1):
                    error = future.result()
                    if error is None:
                        processed += 1
                    else:
                        print(flush=True)
                        print(error, file=sys.stderr, flush=True)
                        errors += 1
                    print_progress(completed, len(jobs), "processed")
            except KeyboardInterrupt:
                executor.shutdown(wait=True, cancel_futures=True)
                raise
        print(f"Processed {processed} photo(s); {errors} error(s).")
        return 1 if errors else 0
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
