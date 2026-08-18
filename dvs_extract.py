#!/usr/bin/env python3
"""Extract H.264 camera streams from DTI Group DVSS .dvs archives.

The DTI container stores sector-aligned PIC2DTI4 records.  Each video record
contains camera metadata followed by a DTIS264I marker and an Annex-B H.264
payload.  This script leaves the evidence file untouched and writes one raw
.h264 stream per camera.  With --mp4, it also asks ffmpeg to losslessly remux
each stream to a QuickTime-compatible .mp4 file.
"""

from __future__ import annotations

import argparse
import mmap
import re
import shutil
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path


OUTER_MAGIC = b"PIC2DTI4"
VIDEO_MAGIC = b"DTIS264I"
CAMERA_RE = re.compile(rb"(?:^|;)CN:([^;\x00]+);")
MAX_RECORD_SIZE = 64 * 1024 * 1024
COMMON_FRAME_RATES = (10, 12, 15, 20, 24, 25, 30, 50, 60)


def safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return value or "unknown-camera"


def iter_video_records(data: mmap.mmap):
    """Yield (camera_name, FILETIME timestamp, H.264 payload)."""
    position = 0
    archive_size = len(data)

    while True:
        marker = data.find(OUTER_MAGIC, position)
        if marker < 0:
            return

        record_start = marker - 16
        if record_start < 0:
            position = marker + 1
            continue

        record_size = struct.unpack_from("<I", data, record_start)[0]
        repeated_size = struct.unpack_from("<I", data, marker + 8)[0]
        # record_size measures from the PIC2DTI4 marker, while the 16-byte
        # sector header immediately before it is outside that length.
        record_end = marker + record_size

        # The repeated size is a useful guard against a coincidental magic
        # string inside compressed video data.
        if (
            record_size != repeated_size
            or record_size < 64
            or record_size > MAX_RECORD_SIZE
            or record_end > archive_size
        ):
            position = marker + 1
            continue

        video_marker = data.find(VIDEO_MAGIC, marker + len(OUTER_MAGIC), record_end)
        if video_marker < 0:
            position = record_end
            continue

        metadata = data[marker:video_marker]
        camera_match = CAMERA_RE.search(metadata)
        camera = (
            camera_match.group(1).decode("utf-8", errors="replace")
            if camera_match
            else "unknown-camera"
        )

        # In this format, two little-endian fields follow DTIS264I and the
        # Annex-B payload begins exactly 16 bytes after the marker.
        payload_start = video_marker + 16
        prefix = data[payload_start : payload_start + 4]
        if not (prefix.startswith(b"\x00\x00\x01") or prefix == b"\x00\x00\x00\x01"):
            position = record_end
            continue

        timestamp = struct.unpack_from("<Q", data, record_start + 8)[0]
        yield camera, timestamp, data[payload_start:record_end]
        position = record_end


def count_picture_nals(payload: bytes) -> int:
    """Count picture NAL units (DTI emits one slice NAL per frame)."""
    count = 0
    for match in re.finditer(b"\x00\x00\x01", payload):
        nal_offset = match.end()
        if nal_offset < len(payload) and payload[nal_offset] & 0x1F in (1, 5):
            count += 1
    return count


def infer_frame_rate(frame_count: int, first_time: int, last_time: int) -> str:
    span_seconds = (last_time - first_time) / 10_000_000
    if span_seconds <= 1 or frame_count <= 1:
        return "25"
    measured = frame_count / span_seconds
    return str(min(COMMON_FRAME_RATES, key=lambda rate: abs(rate - measured)))


def remux(raw_path: Path, mp4_path: Path, frame_rate: str | None) -> None:
    command = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y"]
    if frame_rate:
        # The older DTI encoder writes an invalid H.264 timing value.  Input
        # -r replaces it while stream-copying; -framerate does not.
        command.extend(["-r", frame_rate])
    command.extend(
        [
            "-fflags",
            "+genpts",
            "-i",
            str(raw_path),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
    )
    subprocess.run(command, check=True)


def extract(
    input_path: Path,
    output_dir: Path,
    selected_cameras: set[str],
    make_mp4: bool,
    keep_raw: bool,
    frame_rate: str | None,
) -> int:
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_name(input_path.stem)
    handles: dict[str, object] = {}
    raw_paths: dict[str, Path] = {}
    counts: Counter[str] = Counter()
    frame_counts: Counter[str] = Counter()
    time_ranges: dict[str, list[int]] = {}

    try:
        with input_path.open("rb") as source:
            data = mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                for camera, timestamp, payload in iter_video_records(data):
                    if selected_cameras and camera not in selected_cameras:
                        continue
                    if camera not in handles:
                        raw_path = output_dir / f"{stem}__{safe_name(camera)}.h264"
                        raw_paths[camera] = raw_path
                        handles[camera] = raw_path.open("wb")
                    handles[camera].write(payload)
                    counts[camera] += 1
                    frame_counts[camera] += count_picture_nals(payload)
                    if camera not in time_ranges:
                        time_ranges[camera] = [timestamp, timestamp]
                    else:
                        time_ranges[camera][0] = min(time_ranges[camera][0], timestamp)
                        time_ranges[camera][1] = max(time_ranges[camera][1], timestamp)
            finally:
                data.close()
    finally:
        for handle in handles.values():
            handle.close()

    if not counts:
        print(f"No matching DTI H.264 records found in {input_path}", file=sys.stderr)
        return 1

    for camera in sorted(counts):
        raw_path = raw_paths[camera]
        print(f"{camera}: {counts[camera]} records -> {raw_path}")
        if make_mp4:
            mp4_path = raw_path.with_suffix(".mp4")
            camera_frame_rate = frame_rate or infer_frame_rate(
                frame_counts[camera], *time_ranges[camera]
            )
            remux(raw_path, mp4_path, camera_frame_rate)
            print(
                f"{camera}: remuxed at {camera_frame_rate} fps without re-encoding -> {mp4_path}"
            )
            if not keep_raw:
                raw_path.unlink()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="DTI/DVSS .dvs archive")
    parser.add_argument(
        "-o", "--output-dir", type=Path, default=Path("dvs-output"), help="output directory"
    )
    parser.add_argument(
        "--camera",
        action="append",
        default=[],
        help="extract only this exact camera name (repeatable)",
    )
    parser.add_argument("--mp4", action="store_true", help="losslessly remux streams to MP4")
    parser.add_argument(
        "--keep-raw", action="store_true", help="keep .h264 files after successful MP4 remux"
    )
    parser.add_argument(
        "--frame-rate",
        help="override the automatically inferred frame rate, e.g. 15 or 30000/1001",
    )
    args = parser.parse_args()

    if not args.input.is_file():
        parser.error(f"input does not exist or is not a file: {args.input}")
    if args.mp4 and shutil.which("ffmpeg") is None:
        parser.error("--mp4 requires ffmpeg in PATH (on macOS: brew install ffmpeg)")

    return extract(
        args.input,
        args.output_dir,
        set(args.camera),
        args.mp4,
        args.keep_raw,
        args.frame_rate,
    )


if __name__ == "__main__":
    raise SystemExit(main())
