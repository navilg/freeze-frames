"""Function-based tests; run with python3 -m unittest discover -s tests -v."""

import io
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Barrier, Event, Lock
from unittest.mock import patch

from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from file_operations import file_version, save_photo
from motion_photos import (
    CAMERA,
    EXTENDED_XMP_HEADER,
    ITEM,
    XMP_HEADER,
    read_motion_photo,
    strip_motion_photo,
)
from freeze_photos import OVERWRITE_WARNING, confirm_photos, main, parse_arguments
from photo_list import create_photo_pager


def segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def box(kind: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


def video() -> bytes:
    return (
        box(b"ftyp", b"isom\x00\x00\x00\x00isom")
        + box(b"mdat", b"video payload")
        + box(b"moov", b"movie metadata")
    )


def still(xmp: bytes | None = None) -> bytes:
    # Marker-level fixture: EXIF contains a misleading embedded EOI marker.
    metadata = segment(0xE1, b"Exif\x00\x00thumbnail\xff\xd9")
    if xmp is not None:
        metadata += segment(0xE1, XMP_HEADER + xmp)
    scan = segment(0xDA, b"") + b"\x10\xff\x00\xd9\x20\xff\xd0\x30"
    return b"\xff\xd8" + metadata + scan + b"\xff\xd9"


def motion_xmp() -> bytes:
    return b"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
    <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"
      xmlns:dc="http://purl.org/dc/elements/1.1/"
      GCamera:MotionPhoto="1" GCamera:MicroVideoOffset="12345" dc:title="Keep me">
      <GCamera:MotionPhotoVersion>1</GCamera:MotionPhotoVersion>
      <Container:Directory xmlns:Container="http://ns.google.com/photos/1.0/container/">
        <rdf:Seq xmlns:Item="http://ns.google.com/photos/1.0/container/item/">
          <rdf:li><Container:Item Item:Semantic="Primary" Item:Mime="image/jpeg"/></rdf:li>
          <rdf:li><Container:Item Item:Semantic="MotionPhoto" Item:Mime="video/mp4"
             Item:Length="12345"/></rdf:li>
        </rdf:Seq>
      </Container:Directory>
    </rdf:Description></rdf:RDF></x:xmpmeta>"""


def run_cli(arguments: list[str], answers: tuple[str, ...] = ("y",)):
    output = io.StringIO()
    errors = io.StringIO()
    with (
        redirect_stdout(output),
        redirect_stderr(errors),
        patch("builtins.input", side_effect=answers),
    ):
        status = main(arguments)
    return status, output.getvalue(), errors.getvalue()


def test_lossless_removal_uses_real_jpeg_boundaries():
    image = still()
    assert strip_motion_photo(image + video()) == image
    assert strip_motion_photo(image) is None
    assert strip_motion_photo(b"not an image" + video()) is None


def test_invalid_video_and_stale_metadata_are_not_processed():
    image = still(motion_xmp())
    assert strip_motion_photo(image) is None
    assert strip_motion_photo(image + box(b"ftyp", b"isom0000")) is None
    assert strip_motion_photo(image + video()[:-1]) is None


def test_xmp_removed_without_changing_other_metadata_or_offsets():
    image = still(motion_xmp())
    result = strip_motion_photo(image + video())
    assert result is not None
    assert len(result) == len(image)
    assert b"Exif\x00\x00thumbnail\xff\xd9" in result
    start = result.index(XMP_HEADER) + len(XMP_HEADER)
    end = result.index(b"\xff\xda", start)
    root = ET.fromstring(result[start:end])
    assert not any(
        name.startswith((CAMERA + "MotionPhoto", CAMERA + "MicroVideo"))
        for element in root.iter() for name in element.attrib
    )
    assert not any(
        element.tag.startswith(CAMERA + "MotionPhoto") for element in root.iter()
    )
    assert not any(
        element.get(ITEM + "Semantic") == "MotionPhoto" for element in root.iter()
    )
    assert any(
        element.get("{http://purl.org/dc/elements/1.1/}title") == "Keep me"
        for element in root.iter()
    )


def test_unrelated_xmp_and_gainmap_are_preserved():
    xmp = b'<a xmlns="urn:unrelated" title="Unchanged"/>'
    image = still(xmp)
    gainmap = still()
    assert strip_motion_photo(image + gainmap + video()) == image + gainmap


def test_samsung_trailer_is_removed():
    image = still()
    prefix = b"\x00\x00MotionPhoto_Data"
    result = strip_motion_photo(image + prefix + video() + b"Samsung index SEFT")
    assert result == image + prefix
    assert strip_motion_photo(result) is None


def test_unsupported_metadata_is_reported_without_changing_originals():
    images = [
        still(b"<broken XML") + video(),
        b"\xff\xd8" + segment(0xE1, EXTENDED_XMP_HEADER + b"extended data")
        + still()[2:] + video(),
    ]
    for image in images:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.jpg"
            source.write_bytes(image)
            status, _, errors = run_cli([
                "--input", str(source), "--overwrite-photos"
            ], ())
            assert status == 1
            assert "Skipping" in errors
            assert source.read_bytes() == image


def test_recursive_scan_checks_content_and_preserves_relative_paths():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        nested = base / "album"
        nested.mkdir()
        original = still() + video()
        (nested / "photo.JPG").write_bytes(original)
        (base / "extensionless").write_bytes(original)
        (base / "fake.jpg").write_text("not a JPEG")
        (base / "regular.jpg").write_bytes(still())
        (base / "linked.jpg").symlink_to(nested / "photo.JPG")
        status, output, errors = run_cli(["--input", str(base)])
        destination = base / "output" / "freeze-photos"
        assert status == 0, errors
        assert "Found 2 motion photo(s)" in output
        assert (destination / "album" / "photo.JPG").read_bytes() == still()
        assert (destination / "extensionless").read_bytes() == still()
        assert (nested / "photo.JPG").read_bytes() == original
        assert not (destination / "regular.jpg").exists()


def test_default_input_is_working_directory():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        (base / "photo.jpg").write_bytes(still() + video())
        with patch("freeze_photos.Path.cwd", return_value=base):
            status, _, errors = run_cli([])
        assert status == 0, errors
        assert (base / "output" / "freeze-photos" / "photo.jpg").read_bytes() == still()


def test_single_file_does_not_scan_siblings_and_can_be_renamed():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        source = base / "one.jpg"
        source.write_bytes(still() + video())
        (base / "two.jpg").write_bytes(still() + video())
        destination = base / "renamed.jpg"
        status, output, errors = run_cli([
            "--input", str(source), "--output", str(destination)
        ])
        assert status == 0, errors
        assert "Found 1 motion photo(s)" in output
        assert destination.read_bytes() == still()


def test_single_file_default_output_and_explicit_false():
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "photo.jpg"
        original = still() + video()
        source.write_bytes(original)
        status, output, errors = run_cli([
            "--input", str(source), "--overwrite-photos", "false"
        ])
        assert status == 0, errors
        assert OVERWRITE_WARNING not in output
        assert source.read_bytes() == original
        assert (source.parent / "output/freeze-photos/photo.jpg").read_bytes() == still()


def test_overwrite_requires_confirmation_and_warns_once():
    for flag in (["--overwrite-photos"], ["--overwrite-photos", "true"]):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.jpg"
            original = still() + video()
            source.write_bytes(original)
            arguments = ["--input", str(source), *flag]
            status, output, _ = run_cli(arguments, ("n",))
            assert status == 0
            assert source.read_bytes() == original
            assert output.count(OVERWRITE_WARNING) == 1
            assert output.index(str(source)) < output.index(OVERWRITE_WARNING)
            status, output, errors = run_cli(arguments)
            assert status == 0, errors
            assert output.count(OVERWRITE_WARNING) == 1
            assert source.read_bytes() == still()
            assert not (source.parent / "output").exists()


def test_pagination_and_cancellation_make_no_changes():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        for number in range(21):
            (base / f"{number:02}.jpg").write_bytes(still() + video())
        status, output, errors = run_cli(["--input", str(base)], ("", "n"))
        assert status == 0, errors
        assert "Page 1" in output and "Page 2" in output
        assert "21. " in output
        assert not (base / "output").exists()
        status, output, _ = run_cli(["--input", str(base)], ("q",))
        assert status == 0
        assert "Page 2" not in output
        assert not (base / "output").exists()


def test_interactive_list_uses_python_pager_before_warning_and_confirmation():
    photos = [Path(f"/photos/photo {number}.jpg") for number in range(25)]
    output = io.StringIO()

    def confirm(prompt: str):
        pager.assert_called_once_with(photos)
        pager.return_value.run.assert_called_once_with()
        assert output.getvalue().count(OVERWRITE_WARNING) == 1
        return "yes"

    with (
        redirect_stdout(output),
        patch.object(output, "isatty", return_value=True),
        patch("freeze_photos.sys.stdin.isatty", return_value=True),
        patch("freeze_photos.create_photo_pager") as pager,
        patch("builtins.input", side_effect=confirm),
    ):
        pager.return_value.run.return_value = True
        assert confirm_photos(photos, True)
    assert "Page 1" not in output.getvalue()


def test_python_pager_handles_navigation_search_and_quit():
    photos = [Path(f"/photos/photo-{number:03}.jpg") for number in range(30)]
    photos.append(Path("/photos/unique-query.jpg"))
    with create_pipe_input() as keyboard:
        with create_app_session(input=keyboard, output=DummyOutput()):
            pager = create_photo_pager(photos)
            keyboard.send_text("\x1b[B \x1b[5~/unique-query\nq")
            assert pager.run() is True
    assert pager.current_buffer.document.current_line == "  31. /photos/unique-query.jpg"
    assert pager.current_buffer.read_only()
    for number, path in enumerate(photos, 1):
        assert f"  {number}. {path}" in pager.current_buffer.text


def test_python_pager_ctrl_c_cancels():
    with create_pipe_input() as keyboard:
        with create_app_session(input=keyboard, output=DummyOutput()):
            pager = create_photo_pager([Path("/photos/photo.jpg")])
            keyboard.send_text("\x03")
            assert pager.run() is False


def test_python_pager_escape_cancels_search_without_cancelling_review():
    with create_pipe_input() as keyboard:
        with create_app_session(input=keyboard, output=DummyOutput()):
            pager = create_photo_pager([Path("/photos/photo.jpg")])
            keyboard.send_text("/missing\x1bq")
            assert pager.run() is True
    assert pager.current_buffer.document.current_line == "  1. /photos/photo.jpg"


def test_closing_python_pager_with_cancel_does_not_confirm():
    output = io.StringIO()
    with (
        redirect_stdout(output),
        patch.object(output, "isatty", return_value=True),
        patch("freeze_photos.sys.stdin.isatty", return_value=True),
        patch("freeze_photos.create_photo_pager") as pager,
        patch("builtins.input") as confirmation,
    ):
        pager.return_value.run.return_value = False
        assert not confirm_photos([Path(f"{number}.jpg") for number in range(21)], False)
    confirmation.assert_not_called()


def test_pager_failure_does_not_confirm_or_change_photos():
    for failure in (OSError("Cannot open terminal"), ValueError("Invalid terminal")):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.jpg"
            original = still() + video()
            source.write_bytes(original)
            output = io.StringIO()
            errors = io.StringIO()
            with (
                redirect_stdout(output),
                redirect_stderr(errors),
                patch.object(output, "isatty", return_value=True),
                patch("freeze_photos.sys.stdin.isatty", return_value=True),
                patch("freeze_photos.create_photo_pager") as pager,
                patch("builtins.input") as confirmation,
            ):
                pager.return_value.run.side_effect = failure
                assert main(["--input", str(source), "--overwrite-photos"]) == 1
            confirmation.assert_not_called()
            assert "Error:" in errors.getvalue()
            assert source.read_bytes() == original
            assert not (source.parent / "output").exists()


def test_output_directory_is_excluded():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        destination = base / "output" / "freeze-photos"
        destination.mkdir(parents=True)
        (destination / "previous.jpg").write_bytes(still() + video())
        (base / "new.jpg").write_bytes(still() + video())
        status, output, errors = run_cli(["--input", str(base)])
        assert status == 0, errors
        assert "Found 1 motion photo(s)" in output
        assert not (destination / "output").exists()


def test_existing_destination_is_not_overwritten():
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "photo.jpg"
        source.write_bytes(still() + video())
        destination = Path(directory) / "existing.jpg"
        destination.write_bytes(b"keep this")
        status, _, errors = run_cli([
            "--input", str(source), "--output", str(destination)
        ], ())
        assert status == 1
        assert "already exists" in errors
        assert destination.read_bytes() == b"keep this"


def test_multiple_photos_cannot_share_output_filename():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        for name in ("one.jpg", "two.jpg"):
            (base / name).write_bytes(still() + video())
        status, _, errors = run_cli([
            "--input", str(base), "--output", str(base / "single.jpg")
        ], ())
        assert status == 1
        assert "exactly one" in errors


def test_overwrite_ignores_output():
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "photo.jpg"
        source.write_bytes(still() + video())
        output = Path(directory) / "unused.jpg"
        status, text, errors = run_cli([
            "--input", str(source), "--output", str(output), "--overwrite-photos"
        ])
        assert status == 0, errors
        assert "ignored" in text
        assert not output.exists()
        assert source.read_bytes() == still()


def test_changed_source_and_late_output_collision_are_rejected():
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "photo.jpg"
        source.write_bytes(still() + video())
        version = file_version(source)
        source.write_bytes(b"changed")
        with unittest.TestCase().assertRaisesRegex(ValueError, "changed"):
            save_photo(source, source, still(), version, True)
        assert source.read_bytes() == b"changed"
        version = file_version(source)
        destination = Path(directory) / "existing.jpg"
        destination.write_bytes(b"keep")
        with unittest.TestCase().assertRaises(FileExistsError):
            save_photo(source, destination, still(), version, False)
        assert destination.read_bytes() == b"keep"
        assert not list(Path(directory).glob(".freeze-photos-*"))


def test_invalid_input_and_damaged_jpeg_report_errors():
    with tempfile.TemporaryDirectory() as directory:
        missing = Path(directory) / "missing"
        status, _, errors = run_cli(["--input", str(missing)], ())
        assert status == 1 and "Input is not" in errors
        (Path(directory) / "damaged.jpg").write_bytes(b"\xff\xd8broken")
        status, _, errors = run_cli(["--input", directory], ())
        assert status == 1 and "Skipping" in errors


def test_eof_during_confirmation_cancels_without_writing():
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "photo.jpg"
        source.write_bytes(still() + video())
        with patch("builtins.input", side_effect=EOFError):
            with redirect_stdout(io.StringIO()):
                assert main(["--input", str(source)]) == 130
        assert not (source.parent / "output").exists()


def test_concurrency_defaults_and_allowed_range():
    for cpus, default in ((8, 4), (7, 3), (2, 1), (1, 1), (None, 1)):
        with patch("freeze_photos.os.cpu_count", return_value=cpus):
            maximum = cpus or 1
            assert parse_arguments([]).concurrency == default
            assert parse_arguments(["--concurrency", "1"]).concurrency == 1
            assert parse_arguments(["--concurrency", str(maximum)]).concurrency == maximum
            for value in ("0", "-1", str(maximum + 1), "1.5", "two"):
                with redirect_stderr(io.StringIO()):
                    with unittest.TestCase().assertRaises(SystemExit) as result:
                        parse_arguments(["--concurrency", value])
                assert result.exception.code == 2


def test_scanning_and_processing_reach_but_do_not_exceed_worker_limit():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        image = still(motion_xmp())
        original = image + video()
        for number in range(6):
            (base / f"{number}.jpg").write_bytes(original)
        lock = Lock()
        barrier = Barrier(2, timeout=10)
        active = {"scan": 0, "process": 0}
        peak = {"scan": 0, "process": 0}
        calls = {"scan": 0, "process": 0}

        def read_in_phase(path: Path, phase: str):
            with lock:
                active[phase] += 1
                calls[phase] += 1
                peak[phase] = max(peak[phase], active[phase])
            try:
                barrier.wait()
                return read_motion_photo(path)
            finally:
                with lock:
                    active[phase] -= 1

        def scan_read(path: Path):
            return read_in_phase(path, "scan")

        def process_read(path: Path):
            return read_in_phase(path, "process")

        def confirm(prompt: str):
            assert calls == {"scan": 6, "process": 0}
            assert not (base / "output").exists()
            return "y"

        output = io.StringIO()
        errors = io.StringIO()
        with (
            patch("freeze_photos.os.cpu_count", return_value=4),
            patch("file_operations.read_motion_photo", side_effect=scan_read),
            patch("freeze_photos.read_motion_photo", side_effect=process_read),
            patch("builtins.input", side_effect=confirm),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            status = main(["--input", str(base), "--concurrency", "2"])
        assert status == 0, errors.getvalue()
        assert peak == {"scan": 2, "process": 2}
        assert calls == {"scan": 6, "process": 6}
        assert "Processed 6 photo(s); 0 error(s)." in output.getvalue()
        expected = strip_motion_photo(original)
        for number in range(6):
            assert (base / f"{number}.jpg").read_bytes() == original
            assert (base / "output/freeze-photos" / f"{number}.jpg").read_bytes() == expected


def test_concurrent_scan_and_processing_errors_are_counted():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        for name in ("one.jpg", "two.jpg"):
            (base / name).write_bytes(still() + video())
        (base / "damaged.jpg").write_bytes(b"\xff\xd8broken")

        def read_with_failure(path: Path):
            if path.name == "one.jpg":
                raise OSError("test read failure")
            return read_motion_photo(path)

        with (
            patch("freeze_photos.os.cpu_count", return_value=2),
            patch("freeze_photos.read_motion_photo", side_effect=read_with_failure),
        ):
            status, text, errors = run_cli(["--input", str(base), "--concurrency", "2"])
        assert status == 1
        assert "Skipping" in errors and "damaged.jpg" in errors
        assert "Failed" in errors and "test read failure" in errors
        assert "Processed 1 photo(s); 2 error(s)." in text
        for completed in range(4):
            assert f"{completed}/3 files scanned" in text
        for completed in range(3):
            assert f"{completed}/2 files processed" in text
        assert (base / "output/freeze-photos/two.jpg").read_bytes() == still()
        assert not (base / "output/freeze-photos/one.jpg").exists()


def test_progress_updates_before_slow_workers_finish():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        for name in ("first.jpg", "second.jpg"):
            (base / name).write_bytes(still() + video())
        scan_progress = Event()
        process_progress = Event()
        original_print = print

        def capture_progress(*args, **kwargs):
            original_print(*args, **kwargs)
            if args and args[0] == "\r1/2 files scanned":
                assert kwargs.get("flush") is True
                assert kwargs.get("end") == ""
                scan_progress.set()
            elif args and args[0] == "\r1/2 files processed":
                assert kwargs.get("flush") is True
                assert kwargs.get("end") == ""
                process_progress.set()

        def scan_read(path: Path):
            if path.name == "first.jpg":
                assert scan_progress.wait(10), "Scan progress waited for the slow file."
            return read_motion_photo(path)

        def process_read(path: Path):
            if path.name == "first.jpg":
                assert process_progress.wait(10), "Processing progress waited for the slow file."
            return read_motion_photo(path)

        with (
            patch("freeze_photos.os.cpu_count", return_value=2),
            patch("file_operations.read_motion_photo", side_effect=scan_read),
            patch("freeze_photos.read_motion_photo", side_effect=process_read),
            patch("builtins.print", side_effect=capture_progress),
        ):
            status, text, errors = run_cli(["--input", str(base), "--concurrency", "2"])
        assert status == 0, errors
        assert scan_progress.is_set() and process_progress.is_set()
        assert f"1. {base / 'first.jpg'}" in text
        assert f"2. {base / 'second.jpg'}" in text
        assert text.index("2/2 files scanned") < text.index("Found 2 motion photo(s)")
        assert text.index("2/2 files processed") < text.index("Processed 2 photo(s)")
        for action in ("scanned", "processed"):
            assert (
                f"\r0/2 files {action}\r1/2 files {action}\r2/2 files {action}\n"
            ) in text
        assert "Saved:" not in text


def test_empty_scan_and_declined_processing_show_accurate_progress():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        status, text, errors = run_cli(["--input", str(base)], ())
        assert status == 0, errors
        assert "\r0/0 files scanned\nNo supported motion photos found." in text
        assert "files processed" not in text
        (base / "photo.jpg").write_bytes(still() + video())
        (base / "notes.txt").write_text("not an image")
        status, text, errors = run_cli(["--input", str(base)], ("n",))
        assert status == 0, errors
        assert "2/2 files scanned" in text
        assert "files processed" not in text
        assert not (base / "output").exists()


def test_sequential_and_concurrent_overwrite_produce_identical_photos():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        originals = [
            still() + video(),
            still(motion_xmp()) + video(),
            still(motion_xmp().replace(b"dc:", b"title:").replace(b"xmlns:dc=", b"xmlns:title="))
            + video(),
        ]
        for workers in (1, 2):
            folder = base / str(workers)
            folder.mkdir()
            for number, content in enumerate(originals):
                (folder / f"{number}.jpg").write_bytes(content)
            with patch("freeze_photos.os.cpu_count", return_value=2):
                status, text, errors = run_cli([
                    "--input", str(folder), "--concurrency", str(workers),
                    "--overwrite-photos",
                ])
            assert status == 0, errors
            assert text.count(OVERWRITE_WARNING) == 1
            assert not (folder / "output").exists()
            for number, content in enumerate(originals):
                assert (folder / f"{number}.jpg").read_bytes() == strip_motion_photo(content)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(
        unittest.FunctionTestCase(function)
        for name, function in sorted(globals().items())
        if name.startswith("test_") and callable(function)
    )
