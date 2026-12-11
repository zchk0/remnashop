import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final, Iterator, Optional

# moov holds only headers and sample tables; a bigger one isn't something we'd parse
_MAX_MOOV_BYTES: Final[int] = 16 * 1024 * 1024


@dataclass(frozen=True, kw_only=True)
class VideoMeta:
    width: int
    height: int
    duration: Optional[int]
    # the video track's sample entry: avc1/avc3 is H.264, hvc1/hev1 HEVC, av01 AV1
    codec: Optional[str] = None
    # AVCProfileIndication: 66 Baseline, 77 Main, 100 High, 110 High 10, 122 High 4:2:2, ...
    avc_profile: Optional[int] = None
    has_audio: bool = False


def _boxes(
    data: bytes, start: int = 0, end: Optional[int] = None
) -> Iterator[tuple[bytes, int, int]]:
    """(type, payload start, payload end) for each box in data[start:end]."""
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            if pos + 16 > end:
                return
            (size,) = struct.unpack_from(">Q", data, pos + 8)
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos + header, pos + size
        pos += size


def _read_moov(file: BinaryIO) -> Optional[bytes]:
    header = file.read(12)
    if len(header) < 12 or header[4:8] != b"ftyp":
        return None
    pos = 0
    while True:
        file.seek(pos)
        head = file.read(16)
        if len(head) < 8:
            return None
        size, kind = struct.unpack_from(">I4s", head)
        header_size = 8
        if size == 1 and len(head) == 16:
            (size,) = struct.unpack_from(">Q", head, 8)
            header_size = 16
        if size < header_size:
            return None
        if kind == b"moov":
            if size > _MAX_MOOV_BYTES:
                return None
            file.seek(pos + header_size)
            payload = file.read(size - header_size)
            return payload if len(payload) == size - header_size else None
        pos += size


def _tkhd_size(data: bytes, start: int) -> tuple[int, int]:
    # version/flags, two times, track id, reserved, duration: 24 bytes, 36 in version 1;
    # then reserved, layer, group, volume, reserved: 16 bytes before the 3x3 matrix
    matrix = start + (36 if data[start] == 1 else 24) + 16
    a, b = struct.unpack_from(">ii", data, matrix)
    width, height = struct.unpack_from(">II", data, matrix + 36)
    width, height = width >> 16, height >> 16
    # a quarter turn in the display matrix: the picture is shown portrait
    return (height, width) if a == 0 and b != 0 else (width, height)


def _duration(data: bytes, start: int) -> Optional[int]:
    version = data[start]
    if version == 1:
        timescale, duration = struct.unpack_from(">IQ", data, start + 20)
    else:
        timescale, duration = struct.unpack_from(">II", data, start + 12)
    return round(duration / timescale) if timescale else None


def _child(data: bytes, start: int, end: int, kind: bytes) -> Optional[tuple[int, int]]:
    return next(((s, e) for k, s, e in _boxes(data, start, end) if k == kind), None)


def _handler(data: bytes, mdia: tuple[int, int]) -> Optional[bytes]:
    hdlr = _child(data, *mdia, b"hdlr")
    # version/flags, pre_defined, then the handler type
    return data[hdlr[0] + 8 : hdlr[0] + 12] if hdlr else None


def _sample_entry(data: bytes, mdia: tuple[int, int]) -> tuple[Optional[str], Optional[int]]:
    """The first sample entry's type and, for H.264, its profile."""
    stsd: Optional[tuple[int, int]] = mdia
    for kind in (b"minf", b"stbl", b"stsd"):
        stsd = _child(data, *stsd, kind) if stsd else None
    if stsd is None:
        return None, None
    # version/flags and the entry count before the entries
    entry = next(_boxes(data, stsd[0] + 8, stsd[1]), None)
    if entry is None:
        return None, None
    kind, start, end = entry
    # a visual sample entry's own fields take 78 bytes before its child boxes
    avcc = _child(data, start + 78, end, b"avcC") if kind in (b"avc1", b"avc3") else None
    # avcC: configurationVersion, then AVCProfileIndication
    profile = data[avcc[0] + 1] if avcc and avcc[1] - avcc[0] >= 2 else None
    return kind.decode("latin-1"), profile


def _moov_meta(moov: bytes) -> Optional[VideoMeta]:
    duration: Optional[int] = None
    size: Optional[tuple[int, int]] = None
    codec: Optional[str] = None
    avc_profile: Optional[int] = None
    has_audio = False
    for kind, start, end in _boxes(moov):
        if kind == b"mvhd":
            duration = _duration(moov, start)
        elif kind == b"trak":
            mdia = _child(moov, start, end, b"mdia")
            handler = _handler(moov, mdia) if mdia else None
            if handler == b"soun":
                has_audio = True
                continue
            if handler != b"vide":
                continue
            # a subtitle or timecode track may come first, so the codec is the video track's
            if mdia and handler == b"vide" and codec is None:
                codec, avc_profile = _sample_entry(moov, mdia)
            tkhd = _child(moov, start, end, b"tkhd")
            if tkhd is None:
                continue
            width, height = _tkhd_size(moov, tkhd[0])
            # the audio track's tkhd is 0x0
            if width and height and size is None:
                size = (width, height)
    if size is None:
        return None
    return VideoMeta(
        width=size[0],
        height=size[1],
        duration=duration,
        codec=codec,
        avc_profile=avc_profile,
        has_audio=has_audio,
    )


def _file_meta(file: BinaryIO) -> Optional[VideoMeta]:
    try:
        moov = _read_moov(file)
        return _moov_meta(moov) if moov is not None else None
    except (OSError, OverflowError, struct.error, IndexError):
        return None


def video_meta(path: Path) -> Optional[VideoMeta]:
    """Picture size, duration and codec from an mp4's moov; None if it can't be read."""
    try:
        with path.open("rb") as file:
            return _file_meta(file)
    except OSError:
        return None
