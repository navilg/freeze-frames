# freeze-frames

Strip the motion. Preserve the moment.

A small, Python tool that removes appended MP4 video from JPEG
motion photos, without re-encoding the still image. Use Python 3.10 or newer.

## Usage

Clone this repository:
```bash
git clone https://github.com/navilg/freeze-frames.git
cd freeze-frames
```

Install the dependencies listed in [requirements.txt](requirements.txt):

```bash
python3 -m venv .venv
source .venv/bin/activate # On windows powershell, run: .\.venv\Script\Activate.ps1
python3 -m pip install -r requirements.txt
```

Run one of below commands as per your preference:

```bash
# Scan the current working directory and its subdirectories.
python3 freeze_frames.py

# Scan a directory and save copies to Photos/output/freeze-frames/.
python3 freeze_frames.py --input /path/to/Photos

# Choose an output directory; preserve the input's subdirectory structure.
python3 freeze_frames.py --input /path/to/Photos --output /path/to/StillPhotos

# Process only one photo, without scanning its siblings.
python3 freeze_frames.py --input /path/to/photo.jpg

# Choose a filename for the output photo.
python3 freeze_frames.py --input /path/to/photo.jpg --output /path/to/still.jpg

# Replace originals instead of creating output copies.
python3 freeze_frames.py --input /path/to/Photos --overwrite-photos

# Use four workers for both scanning and processing (if at least four CPUs).
python3 freeze_frames.py --input /path/to/Photos --concurrency 4
```

### Options

| Flag | Default | Meaning |
| --- | --- | --- |
| `--input` | Current working directory | A photo or directory to scan recursively. |
| `--output` | `output/freeze-frames` inside the input directory | Output directory or `.jpg`/`.jpeg` filename. For a single input file, the default directory is inside that file's parent directory. |
| `--overwrite-photos` | `false` | Overwrite originals and ignore `--output`. Both `--overwrite-photos` and `--overwrite-photos true` enable it; `--overwrite-photos false` keeps originals. |
| `--concurrency` | Half the logical CPU count, rounded down (minimum 1) | Number of worker threads for both scanning and processing. Must be between 1 and the logical CPU count, inclusive. |

An existing directory is always treated as a directory. Otherwise, an output
path ending in `.jpg` or `.jpeg` is treated as a filename; other paths are
directories. An output filename requires exactly one detected motion photo.

Scanning and processing use separate thread pools, so processing still starts
only after confirmation. Use `--concurrency 1` for sequential work. If the CPU
count cannot be determined, the default and maximum are both 1. Threads overlap
file I/O; speedups depend on storage performance and workload, and CPU-heavy
Python work is still limited by the interpreter's GIL on standard builds.
The photo list remains in discovery order; progress advances as workers finish.

Both stages update a single counter line after every completed file, for example
`1300/2689 files scanned` or `42/100 files processed`. Scanning totals include
all discovered files, including non-images, skipped files, and failed checks,
but exclude files inside the output directory. Processing totals include only
the confirmed motion photos; failed attempts also advance the counter. The final
summary reports successful photos and errors separately. Progress starts at zero
after directory discovery and is flushed immediately. Counters use carriage
returns (`\r`) to update in place, with a newline when the stage finishes.
Errors appear on separate lines, then the counter resumes. Individual successful
saves are not printed, keeping the display compact. Redirected output contains
the same carriage returns.

### Review before processing

1. The tool scans first and lists only supported photos with actual embedded
   video. File contents, not extensions, determine whether a file is a JPEG.
2. In an interactive terminal, a full-screen Python viewer displays the list.
   Use arrow keys to scroll, Space/Page Down for the next page, `b`/Page Up to
   go back, and `/` to search (Enter accepts the search; Escape cancels it).
   Press `q` to close the list and continue to confirmation, or Ctrl-C to cancel.
   This works through `prompt_toolkit` on Windows, macOS, and Linux.
   When input/output is redirected, built-in pagination shows 20 photos at a
   time: press Enter for the next page or `q` to cancel.
3. If overwriting is enabled, this warning appears once after the complete list:

   > Original photos will be overwritten and cannot be recovered if not backed up

4. Enter `y` or `yes` at the final prompt to process the listed photos. Any other
   response cancels. No output directories or photos are created before approval.

## Safety and supported files

**Disclaimer:** This tool is provided without guarantees that it will correctly
identify or process every file, or preserve data in every situation. Processing
can fail or produce an unusable file. Always keep a separate backup of your
photos before using this tool. This is especially important with
`--overwrite-photos`: overwritten originals may not be recoverable, and you are
responsible for verifying your backups before proceeding.

- Supports JPEGs with appended MP4 video, including common Google/Pixel and
  Samsung motion-photo layouts. Separate Apple Live Photo image/video pairs,
  HEIC, AVIF, and other image formats are not supported.
- Ordinary photos are left alone and are not copied to the output directory.
- Encoded still-image bytes are not re-encoded. EXIF and other non-XMP JPEG
  segments are preserved. Recognized Google motion-photo properties and video
  directory entries are removed from standard XMP packets; unrelated XMP
  properties are retained.
- XMP packet lengths are kept unchanged so existing image offsets remain valid.
  Still-image data before the video, including an Ultra HDR gain map, is retained.
  Extended XMP, malformed JPEG/XMP, and packets that cannot be safely updated are
  reported and skipped rather than rewritten.
- The selected output directory is excluded from recursive scanning. Symbolic
  links encountered during recursion are skipped.
- Existing output files are never replaced. Choose a different output location
  if a destination already exists. The input directory itself and its ancestors
  cannot be used as the output directory.
- Writes use a temporary file in the destination directory. Originals are
  replaced atomically only in overwrite mode. Copy mode publishes files using
  hard links to avoid replacing a file created concurrently; the output
  filesystem must support hard links. File permission bits and timestamps are
  copied where supported, but ownership is not copied.
- Photos changed since scanning are rejected. Keep the input files unchanged
  until processing finishes, and back up originals before using overwrite mode.
- Each worker handles one JPEG at a time, so memory usage grows with concurrency.
  Video detection validates MP4 box
  boundaries and the presence of movie/media boxes; it does not decode video.
- Scan and processing errors are printed explicitly. Exit status is `0` for
  success, no matches, or a declined confirmation; `1` for file/processing errors;
  `2` for invalid command-line arguments; and `130` for interrupted input.
- Interrupting an active scan or processing run cancels queued work and waits
  for already-running workers to finish. Photos already saved are not rolled back.

## Benefits of removing motion

- **Save storage space:** the appended video is removed while the still image is
  kept, often making each photo substantially smaller.
- **Simplify sharing and compatibility:** the result is a standard still JPEG,
  which is easier to share and use in apps and services that do not support
  motion photos.
- **Keep only the moment you want:** removing the clip avoids accidental
  playback of the captured motion and leaves a simpler, still-photo collection.
- **Reduce incidental capture:** motion clips can include extra moments around
  the still image; removing them keeps those moments out of the resulting file.

## Code layout

- [freeze_frames.py](freeze_frames.py): arguments, pagination, confirmation, and workflow.
- [photo_list.py](photo_list.py): cross-platform interactive photo viewer.
- [motion_photos.py](motion_photos.py): JPEG/MP4 detection and motion metadata removal.
- [file_operations.py](file_operations.py): scanning, output paths, and safe writes.
- [tests/test_freeze_frames.py](tests/test_freeze_frames.py): function-based regression tests.

After installing the requirements, run the tests:

```bash
python3 -m unittest discover -s tests -v
```
