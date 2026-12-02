"""Video intake (stretch): user-uploaded screen recording -> keyframes + transcript.

Requires ffmpeg in the container (already in the Dockerfile).
Run this in an async worker (Cloud Run job via Pub/Sub) for long videos.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

MAX_SECONDS = 90
MAX_FRAMES = 12


def extract_keyframes(video_path: Path, scene_threshold: float = 0.3) -> list[bytes]:
    with tempfile.TemporaryDirectory() as tmp:
        pattern = str(Path(tmp) / "f_%03d.jpg")
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-t", str(MAX_SECONDS), "-i", str(video_path),
                "-vf", f"select='gt(scene,{scene_threshold})',scale=768:-1",
                "-vsync", "vfr", "-frames:v", str(MAX_FRAMES), pattern,
            ],
            check=True,
        )
        frames = sorted(Path(tmp).glob("f_*.jpg"))
        return [f.read_bytes() for f in frames]


def extract_audio(video_path: Path, out_path: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-t", str(MAX_SECONDS),
         "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(out_path)],
        check=True,
    )
    return out_path


async def transcribe(audio_path: Path) -> str:
    from ..llm import client

    with audio_path.open("rb") as f:
        resp = await client().audio.transcriptions.create(model="whisper-1", file=f)
    return resp.text
