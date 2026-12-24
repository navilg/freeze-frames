"""Find appended MP4 videos and remove their motion-photo metadata."""

import io
import xml.etree.ElementTree as ET
from pathlib import Path
from threading import Lock


XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
EXTENDED_XMP_HEADER = b"http://ns.adobe.com/xmp/extension/\x00"
CAMERA = "{http://ns.google.com/photos/1.0/camera/}"
CONTAINER = "{http://ns.google.com/photos/1.0/container/}"
ITEM = "{http://ns.google.com/photos/1.0/container/item/}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
XMP_NAMESPACE_LOCK = Lock()


def jpeg_segments(data: bytes) -> tuple[list[tuple[int, int, int]], int]:
    """Return JPEG marker ranges and the end of the primary still image."""
    segments = []
    position = 2
    in_scan = False
    saw_scan = False
    while position < len(data):
        if in_scan:
            position = data.find(b"\xff", position)
            if position == -1:
                break
        if data[position] != 0xFF:
            raise ValueError("Invalid JPEG marker.")
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position == len(data):
            break
        marker = data[position]
        position += 1
        if in_scan and (marker == 0 or 0xD0 <= marker <= 0xD7):
            continue
        if marker == 0xD9:
            if not saw_scan:
                raise ValueError("JPEG has no image scan.")
            return segments, position
        in_scan = False
        if marker == 0x01:
            continue
        if marker in (0, 0xD8) or 0xD0 <= marker <= 0xD7:
            raise ValueError("Unexpected JPEG marker.")
        length = int.from_bytes(data[position:position + 2], "big")
        end = position + length
        if length < 2 or end > len(data):
            raise ValueError("Truncated JPEG segment.")
        segments.append((marker, position + 2, end))
        position = end
        if marker == 0xDA:
            in_scan = True
            saw_scan = True
    raise ValueError("JPEG has no end-of-image marker.")


def has_mp4(data: bytes, start: int, samsung: bool) -> bool:
    """Check MP4 box boundaries, not just an incidental 'ftyp' string."""
    position = start
    found = set()
    while position + 8 <= len(data):
        size = int.from_bytes(data[position:position + 4], "big")
        kind = data[position + 4:position + 8]
        header_size = 8
        if size == 1:
            if position + 16 > len(data):
                return False
            size = int.from_bytes(data[position + 8:position + 16], "big")
            header_size = 16
        elif size == 0:
            size = len(data) - position
        if size < header_size or position + size > len(data):
            break
        if not found and (kind != b"ftyp" or size < header_size + 8):
            return False
        found.add(kind)
        position += size
    complete = {b"ftyp", b"moov", b"mdat"} <= found
    return complete and (
        position == len(data) or (samsung and data.endswith(b"SEFT"))
    )


def find_video(data: bytes, image_end: int) -> int | None:
    """Locate a complete appended MP4, including older Samsung layouts."""
    samsung = b"MotionPhoto_Data" in data[image_end:]
    position = data.find(b"ftyp", image_end + 4)
    while position != -1:
        start = position - 4
        if has_mp4(data, start, samsung):
            return start
        position = data.find(b"ftyp", position + 4)
    return None


def clean_xmp(packet: bytes) -> bytes:
    """Remove motion properties while retaining unrelated XMP properties."""
    try:
        root = ET.fromstring(packet)
    except ET.ParseError as error:
        raise ValueError(f"Cannot safely update invalid XMP: {error}") from error
    changed = False

    def is_motion_property(name: str) -> bool:
        return name.startswith((CAMERA + "MotionPhoto", CAMERA + "MicroVideo"))

    for element in root.iter():
        for name in list(element.attrib):
            if is_motion_property(name):
                del element.attrib[name]
                changed = True
        for child in list(element):
            if is_motion_property(child.tag):
                element.remove(child)
                changed = True
            elif child.tag == CONTAINER + "Directory":
                for sequence in child.iter(RDF + "Seq"):
                    for entry in list(sequence):
                        if any(
                            item.get(ITEM + "Semantic") == "MotionPhoto"
                            or (item.tag == ITEM + "Semantic" and item.text == "MotionPhoto")
                            for item in entry.iter()
                        ):
                            sequence.remove(entry)
                            changed = True

    if not changed:
        return packet

    # ElementTree's namespace registry is shared by all worker threads.
    with XMP_NAMESPACE_LOCK:
        for _, namespace in ET.iterparse(io.BytesIO(packet), events=("start-ns",)):
            prefix, uri = namespace
            if not (prefix.startswith("ns") and prefix[2:].isdigit()):
                ET.register_namespace(prefix, uri)
        cleaned = ET.tostring(root, encoding="utf-8")
    if len(cleaned) > len(packet):
        raise ValueError("Updated XMP would change image offsets; file left unchanged.")
    return cleaned.ljust(len(packet), b" ")


def strip_motion_photo(data: bytes) -> bytes | None:
    """Return a lossless still JPEG, or None for a non-motion/non-JPEG file."""
    if not data.startswith(b"\xff\xd8"):
        return None
    segments, image_end = jpeg_segments(data)
    video_start = find_video(data, image_end)
    if video_start is None:
        return None
    still = bytearray(data[:video_start])
    for marker, start, end in segments:
        if marker != 0xE1:
            continue
        payload = data[start:end]
        if payload.startswith(EXTENDED_XMP_HEADER):
            raise ValueError("Extended XMP is not supported; file left unchanged.")
        if payload.startswith(XMP_HEADER):
            packet_start = start + len(XMP_HEADER)
            still[packet_start:end] = clean_xmp(data[packet_start:end])
    # Keep all preceding still-image data, including any Ultra HDR gain map.
    return bytes(still)


def read_motion_photo(path: Path) -> bytes | None:
    """Read one file at a time; determine its type from its content."""
    with path.open("rb") as photo:
        if photo.read(2) != b"\xff\xd8":
            return None
        photo.seek(0)
        return strip_motion_photo(photo.read())
