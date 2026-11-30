"""Locations for user-owned emulator assets; no game data is distributed."""

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def game_assets():
    return (
        Path(os.environ.get("DEEPRED_ROM", str(ROOT / "Pokemon_Red/Red.gb"))),
        Path(os.environ.get("DEEPRED_FIXTURES", str(ROOT / "saves"))),
    )
