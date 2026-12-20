# tests/conftest.py
# pytest の共通設定。プロジェクトルートを sys.path に追加して
# agents/, tools/, config/ を直接 import できるようにする。

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


import pytest


@pytest.fixture(autouse=True)
def _no_gemini_call(monkeypatch):
    """テストから Gemini を呼ばない（考察は定型文になる）。"""
    from tools import insight

    async def empty(_):
        return ""

    monkeypatch.setattr(insight, "_generate", empty)
