"""Settings read from environment variables (see .env.example)."""
import os
import secrets
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader so the app runs without extra packages."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


BASE_DIR = Path(__file__).resolve().parent.parent
_load_dotenv(BASE_DIR / ".env")


class Settings:
    def __init__(self) -> None:
        self.data_dir = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
        self.db_path = self.data_dir / "app.db"
        self.upload_dir = self.data_dir / "uploads"

        self.secret_key = os.environ.get("SECRET_KEY") or self._stored_secret()
        self.admin_email = os.environ.get("ADMIN_EMAIL", "")
        self.admin_password = os.environ.get("ADMIN_PASSWORD", "")

        # WhatsApp Cloud API
        self.wa_token = os.environ.get("WHATSAPP_TOKEN", "")
        self.wa_phone_number_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
        self.wa_business_account_id = os.environ.get("WHATSAPP_BUSINESS_ACCOUNT_ID", "")
        self.wa_app_secret = os.environ.get("WHATSAPP_APP_SECRET", "")
        self.wa_verify_token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
        self.wa_api_version = os.environ.get("WHATSAPP_API_VERSION", "v21.0")

        # Defaults that can be changed later on the Settings page
        self.default_country_code = os.environ.get("DEFAULT_COUNTRY_CODE", "91")
        self.default_daily_limit = int(os.environ.get("DAILY_LIMIT", "250"))
        self.default_send_rate = float(os.environ.get("SEND_RATE_PER_SECOND", "5"))

        self.start_worker = os.environ.get("START_WORKER", "1") == "1"
        self.secure_cookies = os.environ.get("SECURE_COOKIES", "0") == "1"

        # Public address, used to show the webhook URL (e.g. wa.evgo.earth).
        self.domain = os.environ.get("DOMAIN", "")
        # Desktop mode: pages only open on this computer; through the
        # tunnel, only the WhatsApp webhook is reachable.
        self.local_only = os.environ.get("LOCAL_ONLY", "0") == "1"

    def _stored_secret(self) -> str:
        """Create a random cookie-signing key once and keep it in the data folder."""
        path = self.data_dir / "secret_key"
        try:
            if path.exists():
                return path.read_text().strip()
            self.data_dir.mkdir(parents=True, exist_ok=True)
            key = secrets.token_urlsafe(48)
            path.write_text(key)
            return key
        except OSError:
            return secrets.token_urlsafe(48)

    @property
    def dry_run(self) -> bool:
        """With no token or phone number ID, nothing is sent to WhatsApp."""
        return not (self.wa_token and self.wa_phone_number_id)


settings = Settings()
