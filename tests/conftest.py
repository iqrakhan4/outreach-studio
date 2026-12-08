"""Shared pytest setup: point the app at a throw-away data folder BEFORE it is imported."""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="outreach_studio_test_")
os.environ["OUTREACH_DIR"] = _TMP
os.environ.pop("GMAIL_APP_PASSWORD", None)
os.environ.pop("GMAIL_ADDRESS", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
