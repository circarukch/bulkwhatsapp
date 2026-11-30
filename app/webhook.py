"""Handle WhatsApp webhooks: delivery statuses and STOP replies."""
import hashlib
import hmac

from . import db as store

STATUS_RANK = {"pending": 0, "sent": 1, "delivered": 2, "read": 3}
STOP_WORDS = {"stop", "unsubscribe", "stop offers", "stop all", "opt out", "optout"}
START_WORDS = {"start", "subscribe", "start offers"}


def valid_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    if not app_secret:
        return True  # not configured (test mode)
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


def _reply_text(message: dict) -> str:
    kind = message.get("type")
    if kind == "text":
        return message.get("text", {}).get("body", "")
    if kind == "button":
        return message.get("button", {}).get("text", "") or message.get("button", {}).get("payload", "")
    if kind == "interactive":
        inter = message.get("interactive", {})
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return reply.get("title", "")
    return ""


def _apply_status(conn, status: dict) -> None:
    wamid = status.get("id")
    new = status.get("status")
    row = conn.execute("SELECT id, status FROM recipients WHERE wamid = ?", (wamid,)).fetchone()
    if row is None:
        return
    if new == "failed":
        err = (status.get("errors") or [{}])[0]
        if row["status"] == "read":
            return
        conn.execute(
            "UPDATE recipients SET status = 'failed', error_code = ?, error_title = ?, updated_at = ? WHERE id = ?",
            (str(err.get("code", "")), err.get("title") or err.get("message", ""), store.now(), row["id"]),
        )
        return
    if new in STATUS_RANK and STATUS_RANK[new] > STATUS_RANK.get(row["status"], -1):
        conn.execute(
            "UPDATE recipients SET status = ?, updated_at = ? WHERE id = ?",
            (new, store.now(), row["id"]),
        )


def process(payload: dict) -> dict:
    """Apply a webhook payload. Returns counts, mainly for tests and logs."""
    result = {"statuses": 0, "opted_out": 0, "opted_in": 0}
    with store.db() as conn:
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for status in value.get("statuses", []):
                    _apply_status(conn, status)
                    result["statuses"] += 1
                for message in value.get("messages", []):
                    phone = message.get("from", "")
                    text = " ".join(_reply_text(message).lower().split())
                    if not phone:
                        continue
                    if text in STOP_WORDS:
                        store.suppress(conn, phone, f"Replied '{text}'", "whatsapp_reply")
                        result["opted_out"] += 1
                    elif text in START_WORDS:
                        row = conn.execute(
                            "SELECT source FROM suppressions WHERE phone = ?", (phone,)
                        ).fetchone()
                        if row and row["source"] == "whatsapp_reply":
                            store.unsuppress(conn, phone)
                            result["opted_in"] += 1
    return result
