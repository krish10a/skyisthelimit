from __future__ import annotations

import logging
import os
import subprocess
import wave
from pathlib import Path

logger = logging.getLogger(__name__)

ASSETS_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "assets"
DEFAULT_ACK_WAV = ASSETS_DIR / "yes_sir.wav"
TARGET_SAMPLE_RATE = 24000


def synthesize_yes_sir_wav(out_path: Path = DEFAULT_ACK_WAV) -> bool:
    """
    Generate a crisp 24 kHz mono 16-bit PCM 'Yes, sir.' WAV using Windows SAPI
    (zero cloud tokens, zero extra deps). Safe to overwrite manually with any custom WAV.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        return False

    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$voices = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'en-*' }; "
        "$male = $voices | Where-Object { $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1; "
        "if ($male) { $s.SelectVoice($male.VoiceInfo.Name) } "
        "elseif ($voices) { $s.SelectVoice(($voices | Select-Object -First 1).VoiceInfo.Name) }; "
        "$s.Rate = 2; "
        "$s.Volume = 95; "
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{str(out_path)}', $fmt); "
        "$s.Speak('Yes, sir.'); "
        "$s.SetOutputToNull(); "
        "$s.Dispose()"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 100:
            logger.info("Generated cached wake ack WAV: %s (%d bytes)", out_path, out_path.stat().st_size)
            return True
        logger.warning("Failed to synthesize yes_sir.wav (rc=%s): %s", res.returncode, res.stderr[:200])
        return False
    except Exception as exc:
        logger.warning("Failed to synthesize yes_sir.wav: %s", exc)
        return False


class WakeAckPlayer:
    """In-memory RAM cache of 24 kHz mono 16-bit PCM 'Yes, sir.' for < 10 ms local playback."""

    def __init__(self, wav_path: Path = DEFAULT_ACK_WAV) -> None:
        self.wav_path = wav_path
        self._pcm_24k_bytes: bytes = b""

    @property
    def is_ready(self) -> bool:
        return len(self._pcm_24k_bytes) > 0

    def ensure_loaded(self, *, auto_generate: bool = True) -> bool:
        if self._pcm_24k_bytes:
            return True
        if not self.wav_path.exists() and auto_generate:
            synthesize_yes_sir_wav(self.wav_path)
        if not self.wav_path.exists():
            return False
        try:
            with wave.open(str(self.wav_path), "rb") as wf:
                self._pcm_24k_bytes = wf.readframes(wf.getnframes())
            return len(self._pcm_24k_bytes) > 0
        except Exception as exc:
            logger.warning("Could not load wake ack WAV %s: %s", self.wav_path, exc)
            return False

    def get_pcm_bytes(self) -> bytes:
        if not self._pcm_24k_bytes:
            self.ensure_loaded(auto_generate=True)
        return self._pcm_24k_bytes
