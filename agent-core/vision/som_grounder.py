from __future__ import annotations

import os
from pathlib import Path
from typing import Any


class LazySomGrounder:
    """
    Optional lazy-loaded OmniParser SoM grounder (Rung 3B).
    Strictly disabled by default (ENABLE_OMNIPARSER_SOM=false) -> 0 MB VRAM during normal use.
    Automatically unloads on WAKE_STANDBY idle sleep.
    """

    def __init__(self, weights_dir: Path | None = None) -> None:
        self.enabled = os.getenv("ENABLE_OMNIPARSER_SOM", "false").strip().lower() in ("1", "true", "yes")
        self.weights_dir = weights_dir or (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "models" / "omniparser"
        )
        self._model: Any | None = None

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def weights_present(self) -> bool:
        return self.weights_dir.exists() and any(self.weights_dir.glob("*.onnx"))

    def can_activate(self) -> bool:
        return self.enabled and self.weights_present

    def unload(self) -> None:
        self._model = None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "weights_present": self.weights_present,
            "loaded": self.is_loaded,
            "vram_mb": 0 if not self.is_loaded else -1,
        }
