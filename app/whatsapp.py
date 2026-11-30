"""Thin client for the official WhatsApp Cloud API (graph.facebook.com).

When no token is configured, DryRunClient is used instead: it pretends to
send so the tool can be tried without messaging anyone."""
import mimetypes
import uuid
from pathlib import Path

import httpx

from .config import settings

# Error codes where waiting and retrying is the right response.
RETRYABLE_CODES = {4, 80007, 130429, 131016, 131056, 133016, 1, 2}
# Error codes that mean the account or token is broken: stop the campaign.
FATAL_CODES = {0, 3, 10, 100, 190, 200, 368, 131031, 131042, 131048, 132000, 132001, 132015, 132016, 132068}


class WhatsAppError(Exception):
    def __init__(self, code, title: str, http_status: int | None = None):
        super().__init__(f"{code}: {title}")
        self.code = code
        self.title = title
        self.http_status = http_status

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE_CODES or (self.http_status or 0) >= 500

    @property
    def fatal(self) -> bool:
        return self.code in FATAL_CODES


def template_payload(phone: str, template_name: str, language: str, header_media_id: str | None) -> dict:
    template: dict = {"name": template_name, "language": {"code": language}}
    if header_media_id:
        template["components"] = [
            {"type": "header", "parameters": [{"type": "image", "image": {"id": header_media_id}}]}
        ]
    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": phone,
        "type": "template",
        "template": template,
    }


class CloudApiClient:
    dry_run = False

    def __init__(self, http: httpx.Client | None = None):
        self.base = f"https://graph.facebook.com/{settings.wa_api_version}"
        self.http = http or httpx.Client(
            timeout=30, headers={"Authorization": f"Bearer {settings.wa_token}"}
        )

    def _check(self, resp: httpx.Response) -> dict:
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400 or "error" in data:
            err = data.get("error", {})
            title = err.get("error_user_msg") or err.get("message") or resp.text[:200]
            raise WhatsAppError(err.get("code", resp.status_code), title, resp.status_code)
        return data

    def send_template(self, phone: str, template_name: str, language: str, header_media_id: str | None) -> str:
        resp = self.http.post(
            f"{self.base}/{settings.wa_phone_number_id}/messages",
            json=template_payload(phone, template_name, language, header_media_id),
        )
        data = self._check(resp)
        return data["messages"][0]["id"]

    def upload_media(self, path: Path) -> str:
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        with path.open("rb") as fh:
            resp = self.http.post(
                f"{self.base}/{settings.wa_phone_number_id}/media",
                data={"messaging_product": "whatsapp", "type": mime},
                files={"file": (path.name, fh, mime)},
            )
        return self._check(resp)["id"]

    def list_templates(self) -> list[dict]:
        if not settings.wa_business_account_id:
            return []
        resp = self.http.get(
            f"{self.base}/{settings.wa_business_account_id}/message_templates",
            params={"fields": "name,language,status,category,components", "limit": 200},
        )
        return self._check(resp).get("data", [])


class DryRunClient:
    """Pretends to send. Used when WHATSAPP_TOKEN is not set."""
    dry_run = True

    def __init__(self):
        self.sent: list[dict] = []

    def send_template(self, phone, template_name, language, header_media_id) -> str:
        self.sent.append(template_payload(phone, template_name, language, header_media_id))
        return f"wamid.DRYRUN.{uuid.uuid4().hex}"

    def upload_media(self, path: Path) -> str:
        return f"dryrun-media-{uuid.uuid4().hex[:12]}"

    def list_templates(self) -> list[dict]:
        return [
            {"name": "evgobus_new_route", "language": "en", "status": "APPROVED", "category": "MARKETING",
             "components": [{"type": "HEADER", "format": "IMAGE"}]},
            {"name": "evgobus_offer", "language": "en", "status": "APPROVED", "category": "MARKETING",
             "components": [{"type": "HEADER", "format": "IMAGE"}]},
        ]


_client = None


def get_client():
    global _client
    if _client is None:
        _client = DryRunClient() if settings.dry_run else CloudApiClient()
    return _client


def set_client(client) -> None:
    """Used by tests to swap in a fake client."""
    global _client
    _client = client
