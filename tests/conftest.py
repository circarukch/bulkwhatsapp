import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["START_WORKER"] = "0"
for key in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_APP_SECRET"):
    os.environ[key] = ""


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    from app import db as store
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "db_path", tmp_path / "app.db")
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    monkeypatch.setattr(settings, "wa_token", "")
    monkeypatch.setattr(settings, "wa_phone_number_id", "")
    monkeypatch.setattr(settings, "wa_app_secret", "")
    monkeypatch.setattr(settings, "wa_verify_token", "verify-me")
    store.init_db()
    yield
