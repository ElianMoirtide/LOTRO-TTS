"""One optional, local CPU narrator per language. No torch or reference audio."""
import json
import math
import os
from pathlib import Path


def voice_spec(base_dir: Path, lang: str) -> dict:
    voices = json.loads((base_dir / "data/piper_voices.json").read_text(encoding="utf-8"))
    if lang not in voices:
        raise ValueError("Piper supports DE, EN, FR and ES. For IT/NL translation choose a cloning engine.")
    return voices[lang]


def voice_template(base_dir: Path, lang: str):
    spec = voice_spec(base_dir, lang)
    voice = spec["voice"]
    # Reuse the normal reference fingerprint and transcript hash for Piper's model and config.
    return voice, base_dir / "models/piper" / (voice + ".onnx"), spec["config_sha256"], lang


class PiperBackend:
    def __init__(self, base_dir: Path, lang: str):
        import onnxruntime as ort
        from piper_tts import PiperConfig, PiperVoice

        self.lang = lang
        self.name, model, _, _ = voice_template(base_dir, lang)
        config = Path(str(model) + ".json")
        if not model.is_file() or not config.is_file():
            raise FileNotFoundError(f"Run Setup TTS for Piper ({lang.upper()}) first.")
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 2) - 1))
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.voice = PiperVoice(
            session=ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"]),
            config=PiperConfig.from_dict(json.loads(config.read_text(encoding="utf-8"))),
            download_dir=model.parent,
        )

    def synthesize(self, text, speed, stop_event):
        import numpy as np
        from piper_tts import SynthesisConfig
        from scipy.signal import resample_poly

        settings = SynthesisConfig(length_scale=self.voice.config.length_scale / speed)
        audio = []
        if not stop_event.is_set():
            for chunk in self.voice.synthesize(text, syn_config=settings):
                if stop_event.is_set():
                    return np.empty(0, dtype=np.float32)
                # The player, subtitles and disk cache use mono PCM at 24 kHz.
                divisor = math.gcd(24000, chunk.sample_rate)
                audio.append(resample_poly(chunk.audio_float_array, 24000 // divisor, chunk.sample_rate // divisor))
        return np.concatenate(audio).astype(np.float32, copy=False) if audio else np.empty(0, dtype=np.float32)
