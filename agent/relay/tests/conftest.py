import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from relaykit import Rig, close_stores  # noqa: E402


@pytest.fixture(autouse=True)
def _close_stores():
    """ほかの道具（TestClient など）が全部終わった後に、試験の DB を閉じて消す。"""
    yield
    close_stores()


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)
