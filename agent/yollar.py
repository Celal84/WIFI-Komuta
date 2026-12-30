"""Dosya yolları. Kaynaktan çalışırken veriler agent/data'da, kurulu Windows programında %LOCALAPPDATA%'da durur."""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent.parent
DATA = (Path(os.environ["LOCALAPPDATA"]) / "AgKontrolMerkezi" if FROZEN else ROOT / "agent" / "data")
DATA.mkdir(parents=True, exist_ok=True)
