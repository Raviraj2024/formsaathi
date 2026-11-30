from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
import wave
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from huggingface_hub import hf_hub_download
from pydantic import BaseModel, Field


MODEL_REPO = "Harsha001/Maya2-Native-GGUF"
MODEL_REVISION = os.getenv("MAYA_MODEL_REVISION", "afbf9e5")
BACKBONE_NAME = os.getenv("MAYA_BACKBONE", "Maya2-Native-Q8_0_ROCMFPX.gguf")
MMPROJ_NAME = os.getenv("MAYA_MMPROJ", "mmproj-Maya2-Native-Q8_0.gguf")
MODEL_DIR = Path(os.getenv("MAYA_MODEL_DIR", "/models"))
OUTPUT_DIR = Path(os.getenv("MAYA_OUTPUT_DIR", "/audio_cache/tmp"))
BINARY = Path(os.getenv("MAYA_BINARY", "/usr/local/bin/llama-tts"))
AUTO_DOWNLOAD = os.getenv("MAYA_AUTO_DOWNLOAD", "true").lower() in {"1", "true", "yes"}
TIMEOUT = int(os.getenv("MAYA_SYNTH_TIMEOUT", "180"))
DEFAULT_VOICE = os.getenv("TTS_VOICE", "Vaidehi")

app = FastAPI(title="FormSaathi Maya 2 Native wrapper", docs_url=None, redoc_url=None)
synthesis_lock = asyncio.Lock()
state: dict[str, object] = {
    "status": "starting",
    "provider": "Maya 2 Native",
    "model_revision": MODEL_REVISION,
    "voice": DEFAULT_VOICE,
    "warmed": False,
    "detail": "Preparing runtime",
}


class SynthesisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    language: str = Field(pattern="^(hi|en)$")
    voice: str = Field(default=DEFAULT_VOICE, max_length=40)


def model_paths() -> tuple[Path, Path]:
    return MODEL_DIR / BACKBONE_NAME, MODEL_DIR / MMPROJ_NAME


def run_synthesis(text: str, language: str, voice: str, output: Path) -> bytes:
    backbone, mmproj = model_paths()
    if not BINARY.exists() or not backbone.exists() or not mmproj.exists():
        raise RuntimeError("Maya runtime or model files are not ready")
    prompt = f"{{{voice}}}: {text}"
    command = [
        str(BINARY), "-m", str(backbone), "-mm", str(mmproj),
        "-ngl", "0", "--tts-lang", language, "-p", prompt,
        "-s", "42", "--output", str(output),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT, check=False)
    if completed.returncode != 0 or not output.exists():
        detail = (completed.stderr or completed.stdout or "Maya synthesis failed")[-400:]
        raise RuntimeError(detail)
    return output.read_bytes()


def duration_seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as audio:
            return audio.getnframes() / audio.getframerate()
    except (wave.Error, OSError, ZeroDivisionError):
        return None


async def prepare() -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    backbone, mmproj = model_paths()
    if not BINARY.exists():
        state.update(status="error", detail="Pinned ROCmFPX llama-tts binary is missing")
        return
    if not backbone.exists() or not mmproj.exists():
        if not AUTO_DOWNLOAD:
            state.update(status="model_missing", detail="Automatic model download is disabled")
            return
        state.update(status="downloading", detail="Downloading pinned Maya model files in the background")
        try:
            for filename in (BACKBONE_NAME, MMPROJ_NAME):
                downloaded = await asyncio.to_thread(
                    hf_hub_download,
                    repo_id=MODEL_REPO,
                    filename=filename,
                    revision=MODEL_REVISION,
                    cache_dir=str(MODEL_DIR / ".hf"),
                )
                target = MODEL_DIR / filename
                if not target.exists():
                    target.symlink_to(Path(downloaded))
        except Exception as exc:
            state.update(status="error", detail=f"Model download failed: {type(exc).__name__}")
            return
    state.update(status="warming", detail="Running one CPU warm-up synthesis")
    warmup = OUTPUT_DIR / "warmup.wav"
    started = time.perf_counter()
    try:
        await asyncio.to_thread(run_synthesis, "नमस्ते, मैं फॉर्म समझने में आपकी मदद करूँगी।", "hi", DEFAULT_VOICE, warmup)
        elapsed = time.perf_counter() - started
        duration = duration_seconds(warmup)
        benchmark = {
            "compute_seconds": round(elapsed, 3),
            "audio_seconds": round(duration, 3) if duration else None,
            "real_time_factor": round(elapsed / duration, 3) if duration else None,
            "cache_hit": False,
            "hardware": os.getenv("MAYA_HARDWARE_NOTE", "container CPU; inspect host for exact model"),
            "model_revision": MODEL_REVISION,
        }
        (MODEL_DIR / "last_benchmark.json").write_text(json.dumps(benchmark, indent=2), encoding="utf-8")
        state.update(status="ready", detail="Maya is ready", warmed=True, benchmark=benchmark)
    except Exception as exc:
        state.update(status="error", detail=f"Warm-up failed: {str(exc)[:200]}")
    finally:
        warmup.unlink(missing_ok=True)


@app.on_event("startup")
async def on_startup() -> None:
    asyncio.create_task(prepare())


@app.get("/health")
def health() -> dict[str, object]:
    return state


@app.post("/synthesize")
async def synthesize(data: SynthesisRequest) -> Response:
    if state.get("status") != "ready":
        raise HTTPException(503, str(state.get("detail", "Maya is not ready")))
    output = OUTPUT_DIR / f"{time.time_ns()}.wav"
    async with synthesis_lock:
        state["active_jobs"] = 1
        try:
            audio = await asyncio.to_thread(run_synthesis, " ".join(data.text.split()), data.language, data.voice, output)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, "Maya synthesis timed out")
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)[:300])
        finally:
            state["active_jobs"] = 0
            output.unlink(missing_ok=True)
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store", "X-TTS-Provider": "Maya-2-Native"})
