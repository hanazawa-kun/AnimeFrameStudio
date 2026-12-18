"""Tests must never read/change the user's application preferences."""
import os
import sys
import tempfile
from pathlib import Path
os.environ.setdefault("AFS_LOG_DIR",tempfile.mkdtemp(prefix="afs_test_logs_"))   # never write into the real profile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from PyQt6.QtCore import QSettings
import studio

@pytest.fixture(autouse=True)
def isolated_settings(tmp_path,monkeypatch):
    monkeypatch.setattr(studio,'QSettings',lambda *args:QSettings(str(tmp_path/'settings.ini'),QSettings.Format.IniFormat))
