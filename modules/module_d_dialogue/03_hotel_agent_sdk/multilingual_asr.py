from __future__ import annotations

import io
import logging
import re
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import sherpa_onnx

logger = logging.getLogger(__name__)

DEFAULT_MODEL_DIR = (
    Path(__file__).resolve().parent
    / "models"
    / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
)


class SenseVoiceAsr:
    """Fast local multilingual ASR (ZH / EN / JA / KO / YUE) powered by sherpa-onnx."""

    def __init__(
        self,
        model_dir: Path | str = DEFAULT_MODEL_DIR,
        *,
        num_threads: int = 4,
    ) -> None:
        self.model_dir = Path(model_dir)
        model_path = self.model_dir / "model.int8.onnx"
        if not model_path.exists():
            model_path = self.model_dir / "model.onnx"
        tokens_path = self.model_dir / "tokens.txt"
        if not model_path.exists() or not tokens_path.exists():
            raise FileNotFoundError(
                f"SenseVoice model files missing under {self.model_dir}"
            )

        t0 = time.perf_counter()
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_path),
            tokens=str(tokens_path),
            num_threads=num_threads,
            use_itn=True,
            language="auto",
            debug=False,
        )
        logger.info(
            "sensevoice_asr_loaded model=%s threads=%d load_ms=%.0f",
            model_path.name,
            num_threads,
            (time.perf_counter() - t0) * 1000,
        )

    def transcribe_pcm(
        self,
        audio_bytes: bytes,
        *,
        sample_rate: int = 16000,
    ) -> tuple[str, str, float]:
        """Decode PCM/WAV bytes -> (text, detected_lang, elapsed_ms)."""
        if not audio_bytes:
            return "", "", 0.0

        samples, sr = _bytes_to_float32(audio_bytes, default_sr=sample_rate)
        duration_s = len(samples) / float(sr) if sr > 0 else 0.0
        if duration_s < 0.15:
            logger.info("asr_audio_too_short duration_s=%.3f", duration_s)
            return "", "", 0.0

        rms = float(np.sqrt(np.mean(samples * samples))) if len(samples) else 0.0
        if rms < 0.008:
            logger.info("asr_audio_silent duration_s=%.2f rms=%.5f", duration_s, rms)
            return "", "", 0.0

        t0 = time.perf_counter()
        stream = self._recognizer.create_stream()
        stream.accept_waveform(sr, samples)
        self._recognizer.decode_stream(stream)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        res = stream.result
        text = (res.text or "").strip()
        lang = _clean_lang_tag(getattr(res, "lang", "") or "")
        logger.info(
            "sensevoice_asr_done sr=%d duration_s=%.2f rms=%.4f lang=%s asr_ms=%.1f text=%r",
            sr,
            duration_s,
            rms,
            lang,
            elapsed_ms,
            text,
        )
        if not _is_meaningful_transcript(text):
            logger.info("asr_noise_filtered text=%r rms=%.4f", text, rms)
            return "", lang, elapsed_ms
        return text, lang, elapsed_ms


def _bytes_to_float32(audio_bytes: bytes, *, default_sr: int = 16000) -> tuple[np.ndarray, int]:
    # Support WAV container if present; otherwise raw 16-bit signed little-endian mono PCM.
    if len(audio_bytes) >= 44 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            sr = wf.getframerate()
            channels = wf.getnchannels()
            raw = wf.readframes(wf.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            arr = arr.reshape(-1, channels).mean(axis=1)
        return arr, sr

    # Trim odd trailing byte if stream got truncated by 1 byte.
    usable_len = len(audio_bytes) - (len(audio_bytes) % 2)
    arr = np.frombuffer(audio_bytes[:usable_len], dtype="<i2").astype(np.float32) / 32768.0
    return arr, default_sr


def _clean_lang_tag(raw: str) -> str:
    return raw.strip().strip("<|>").strip()


def _is_meaningful_transcript(text: str) -> bool:
    """Reject bare punctuation ('.', '。', '?!') or stray single ASCII letters ('I.')."""
    core = re.sub(r"[\s\.,!?;:'\"`~\-\(\)\[\]{}。，！？；：、…—·《》「」『』]+", "", text)
    if not core:
        return False
    # Single stray ASCII character (e.g. 'I', 'a') is almost always noise hallucination.
    if len(core) == 1 and core.isascii():
        return False
    return True


def extract_sample_rate(param: Any, default: int = 16000) -> int:
    if param is None:
        return default
    for attr in ("to_dict", "as_dict"):
        fn = getattr(param, attr, None)
        if callable(fn):
            try:
                data = fn()
                if isinstance(data, dict):
                    for key in ("sampleRate", "sample_rate", "rate"):
                        val = data.get(key)
                        if val is not None:
                            sr = int(val)
                            if 8000 <= sr <= 48000:
                                return sr
            except Exception:  # noqa: BLE001
                pass
    return default
