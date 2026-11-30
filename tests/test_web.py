import io
import re

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app import auth, sender
from app import db as store
from app.main import app
from app.whatsapp import DryRunClient, set_client


def _xlsx(rows):
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def logged_in_client() -> TestClient:
    auth.create_user("team@example.com", "Team", "password123")
    client = TestClient(app)
    token = _csrf(client.get("/login").text)
    r = client.post("/login", data={"email": "team@example.com", "password": "password123", "csrf": token})
    assert r.status_code == 200 and "Campaigns" in r.text
    return client


def test_pages_need_login():
    client = TestClient(app)
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_wrong_password():
    auth.create_user("team@example.com", "Team", "password123")
    client = TestClient(app)
    token = _csrf(client.get("/login").text)
    r = client.post("/login", data={"email": "team@example.com", "password": "nope", "csrf": token})
    assert "Wrong email or password" in r.text


def test_post_without_csrf_is_rejected():
    client = logged_in_client()
    r = client.post("/optouts", data={"phone": "9876543210"})
    assert r.status_code == 400


def test_full_campaign_flow_in_test_mode():
    set_client(DryRunClient())
    client = logged_in_client()
    with store.db() as conn:
        store.suppress(conn, "918123456789", "test", "manual")

    page = client.get("/campaigns/new")
    assert "evgobus_offer" in page.text
    token = _csrf(page.text)
    sheet = _xlsx([["Name", "Mobile"], ["A", 9876543210], ["B", "98765 43210"], ["C", "8123456789"], ["D", "123"], ["E", "7012345678"]])
    image = b"\xff\xd8\xff\xe0fakejpeg"
    r = client.post(
        "/campaigns",
        data={"name": "December offer", "template": "evgobus_offer|en", "csrf": token},
        files={"sheet": ("list.xlsx", sheet), "image": ("offer.jpg", image, "image/jpeg")},
    )
    assert r.status_code == 200
    html = r.text
    assert "Check before sending" in html
    assert "Send to 2 numbers" in html   # 1 duplicate, 1 invalid, 1 opted out removed
    cid = int(re.search(r"/campaigns/(\d+)/action", html).group(1))

    rejected = load_workbook(io.BytesIO(client.get(f"/campaigns/{cid}/rejected.xlsx").content)).active
    assert rejected.cell(2, 2).value == "123"

    r = client.post(f"/campaigns/{cid}/test", data={"phone": "9876500000", "csrf": token})
    assert "Test message sent to +919876500000" in r.text

    r = client.post(f"/campaigns/{cid}/action", data={"action": "start", "csrf": token})
    assert "Sending started" in r.text
    sender.run_once(sleep=lambda _: None)
    r = client.get(f"/campaigns/{cid}")
    assert "Done" in r.text or "done" in r.text

    report = load_workbook(io.BytesIO(client.get(f"/campaigns/{cid}/report.xlsx").content)).active
    phones = sorted(report.cell(row, 1).value for row in range(2, report.max_row + 1))
    assert phones == ["+917012345678", "+919876543210"]


def test_bad_sheet_shows_error():
    client = logged_in_client()
    token = _csrf(client.get("/campaigns/new").text)
    r = client.post(
        "/campaigns",
        data={"name": "x", "template": "evgobus_offer|en", "csrf": token},
        files={"sheet": ("list.xls", b"x")},
    )
    assert "save as .xlsx" in r.text


def test_optout_add_and_remove():
    client = logged_in_client()
    token = _csrf(client.get("/optouts").text)
    r = client.post("/optouts", data={"phone": "98765 43210", "csrf": token})
    assert "+919876543210 won" in r.text
    r = client.post("/optouts/remove", data={"phone": "919876543210", "csrf": token})
    with store.db() as conn:
        assert not store.is_suppressed(conn, "919876543210")


def test_webhook_verify_and_receive():
    client = TestClient(app)
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"})
    assert r.text == "42"
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "42"})
    assert r.status_code == 403
    payload = {"entry": [{"changes": [{"value": {"messages": [{"from": "919876543210", "type": "text", "text": {"body": "STOP"}}]}}]}]}
    assert client.post("/webhook", json=payload).status_code == 200
    with store.db() as conn:
        assert store.is_suppressed(conn, "919876543210")


def test_webhook_rejects_unsigned_when_live(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "wa_token", "t")
    monkeypatch.setattr(settings, "wa_phone_number_id", "1")
    client = TestClient(app)
    assert client.post("/webhook", json={}).status_code == 403


def test_local_only_hides_tool_from_tunnel(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "local_only", True)
    client = TestClient(app)
    assert client.get("/login").status_code == 200
    assert client.get("/login", headers={"Cf-Connecting-Ip": "1.2.3.4"}).status_code == 404
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "7"},
                   headers={"Cf-Connecting-Ip": "1.2.3.4"})
    assert r.text == "7"
