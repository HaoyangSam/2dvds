"""pytest 公共夹具与向量加载工具。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
VECTORS_DIR = REPO_ROOT / "contracts" / "vectors"


@pytest.fixture(scope="session")
def time_vectors() -> dict:
    return json.loads((VECTORS_DIR / "time_vectors.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def transform_vectors() -> dict:
    return json.loads((VECTORS_DIR / "transform_vectors.json").read_text(encoding="utf-8"))
