import hashlib
import hmac
import json

import httpx
import pytest

from app import db as store
from app import sender, webhook
from app.whatsapp import CloudApiClient, WhatsAppError, set_client, template_payload


class FakeClient:
    dry_run = False

    def __init__(self, fail=None):
        self.sent = []
        self.fail = fail or {}  # phone -> WhatsAppError

    def send_template(self, phone, template_name, language, media_id):
        if phone in self.fail:
            raise self.fail[phone]
        self.sent.append(phone)
        return f"wamid.{phone}"

    def upload_media(self, path):
        return "media-1"

    def list_templates(self):
        return []


def make_campaign(phones, status="sending"):
    with store.db() as conn:
        cid = conn.execute(
            "INSERT INTO campaigns (name, template_name, language, status, created_at, started_at)"
            " VALUES ('Test', 'evgobus_offer', 'en', ?, ?, ?)",
            (status, store.now(), store.now()),
        ).lastrowid
        conn.executemany("INSERT INTO recipients (campaign_id, phone) VALUES (?, ?)", [(cid, p) for p in phones])
    return cid


def counts(cid):
    with store.db() as conn:
        return store.campaign_counts(conn, cid)


def no_sleep(_):
    pass


def test_sends_all_and_finishes():
    client = FakeClient()
    set_client(client)
    cid = make_campaign(["911", "912", "913"])
    assert sender.run_once(sleep=no_sleep) == 3
    assert client.sent == ["911", "912", "913"]
    assert counts(cid)["sent"] == 3
    with store.db() as conn:
        assert conn.execute("SELECT status FROM campaigns WHERE id = ?", (cid,)).fetchone()["status"] == "done"


def test_respects_daily_limit():
    store.set_setting("daily_limit", 2)
    client = FakeClient()
    set_client(client)
    cid = make_campaign(["911", "912", "913"])
    assert sender.run_once(sleep=no_sleep) == 2
    assert sender.run_once(sleep=no_sleep) == 0
    with store.db() as conn:
        c = conn.execute("SELECT status, note FROM campaigns WHERE id = ?", (cid,)).fetchone()
    assert c["status"] == "sending" and "Daily limit" in c["note"]
    assert counts(cid)["pending"] == 1


def test_skips_numbers_that_opted_out_mid_campaign():
    client = FakeClient()
    set_client(client)
    cid = make_campaign(["911", "912"])
    with store.db() as conn:
        store.suppress(conn, "912", "test", "manual")
    sender.run_once(sleep=no_sleep)
    assert client.sent == ["911"]
    assert counts(cid)["skipped"] == 1


def test_recipient_error_marks_failed_and_continues():
    client = FakeClient(fail={"912": WhatsAppError(131026, "Message undeliverable", 400)})
    set_client(client)
    cid = make_campaign(["911", "912", "913"])
    sender.run_once(sleep=no_sleep)
    c = counts(cid)
    assert c["sent"] == 2 and c["failed"] == 1


def test_fatal_error_pauses_campaign():
    client = FakeClient(fail={"912": WhatsAppError(190, "Token expired", 401)})
    set_client(client)
    cid = make_campaign(["911", "912", "913"])
    sender.run_once(sleep=no_sleep)
    with store.db() as conn:
        c = conn.execute("SELECT status, note FROM campaigns WHERE id = ?", (cid,)).fetchone()
    assert c["status"] == "paused" and "190" in c["note"]
    assert counts(cid)["pending"] == 2  # 912 kept for retry after fixing


def test_throttle_keeps_number_pending():
    client = FakeClient(fail={"911": WhatsAppError(130429, "Rate limit hit", 429)})
    set_client(client)
    cid = make_campaign(["911"])
    sender.run_once(sleep=no_sleep)
    with store.db() as conn:
        c = conn.execute("SELECT status, note FROM campaigns WHERE id = ?", (cid,)).fetchone()
    assert c["status"] == "sending" and "slow down" in c["note"]
    assert counts(cid)["pending"] == 1


def test_paused_campaign_is_not_sent():
    client = FakeClient()
    set_client(client)
    make_campaign(["911"], status="paused")
    assert sender.run_once(sleep=no_sleep) == 0
    assert client.sent == []


def status_payload(wamid, status, errors=None):
    s = {"id": wamid, "status": status, "recipient_id": "911"}
    if errors:
        s["errors"] = errors
    return {"entry": [{"changes": [{"value": {"statuses": [s]}}]}]}


def message_payload(phone, message):
    message = {"from": phone, **message}
    return {"entry": [{"changes": [{"value": {"messages": [message]}}]}]}


def test_webhook_status_only_moves_forward():
    set_client(FakeClient())
    cid = make_campaign(["911"])
    sender.run_once(sleep=no_sleep)
    webhook.process(status_payload("wamid.911", "read"))
    webhook.process(status_payload("wamid.911", "delivered"))  # arrives late
    assert counts(cid)["read"] == 1


def test_webhook_failed_records_error():
    set_client(FakeClient())
    cid = make_campaign(["911"])
    sender.run_once(sleep=no_sleep)
    webhook.process(status_payload("wamid.911", "failed", [{"code": 131049, "title": "Not delivered to maintain ecosystem"}]))
    with store.db() as conn:
        r = conn.execute("SELECT status, error_code FROM recipients WHERE campaign_id = ?", (cid,)).fetchone()
    assert r["status"] == "failed" and r["error_code"] == "131049"


@pytest.mark.parametrize("message", [
    {"type": "text", "text": {"body": "  STOP "}},
    {"type": "button", "button": {"text": "Stop offers", "payload": "Stop offers"}},
])
def test_webhook_stop_adds_opt_out_and_start_removes(message):
    webhook.process(message_payload("919876543210", message))
    with store.db() as conn:
        assert store.is_suppressed(conn, "919876543210")
    webhook.process(message_payload("919876543210", {"type": "text", "text": {"body": "start"}}))
    with store.db() as conn:
        assert not store.is_suppressed(conn, "919876543210")


def test_start_does_not_undo_manual_opt_out():
    with store.db() as conn:
        store.suppress(conn, "919876543210", "complained", "manual")
    webhook.process(message_payload("919876543210", {"type": "text", "text": {"body": "START"}}))
    with store.db() as conn:
        assert store.is_suppressed(conn, "919876543210")


def test_signature_check():
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert webhook.valid_signature("secret", body, sig)
    assert not webhook.valid_signature("secret", body, "sha256=bad")
    assert not webhook.valid_signature("secret", body, None)


def test_cloud_api_request_shape_and_errors():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["json"] = json.loads(request.content)
        if seen["json"]["to"] == "910":
            return httpx.Response(400, json={"error": {"code": 132001, "message": "Template name does not exist"}})
        return httpx.Response(200, json={"messages": [{"id": "wamid.ABC"}]})

    from app.config import settings
    settings.wa_phone_number_id = "12345"
    client = CloudApiClient(http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.send_template("919876543210", "evgobus_offer", "en", "media-9") == "wamid.ABC"
    assert seen["url"].endswith("/12345/messages")
    assert seen["json"] == template_payload("919876543210", "evgobus_offer", "en", "media-9")
    assert seen["json"]["template"]["components"][0]["parameters"][0]["image"]["id"] == "media-9"
    with pytest.raises(WhatsAppError) as exc:
        client.send_template("910", "nope", "en", None)
    assert exc.value.code == 132001 and exc.value.fatal
