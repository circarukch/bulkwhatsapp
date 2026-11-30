"""Background sender. Works through campaigns marked 'sending', one message
at a time, staying under the daily limit and the per-second rate."""
import logging
import threading
import time

from . import db as store
from .whatsapp import WhatsAppError, get_client

log = logging.getLogger("sender")

# Max attempts for a temporary error before the number is marked failed.
MAX_RETRIES = 3


def _set_note(conn, campaign_id: int, note: str | None) -> None:
    conn.execute("UPDATE campaigns SET note = ? WHERE id = ?", (note, campaign_id))


def _finish_if_done(conn, campaign_id: int) -> bool:
    pending = conn.execute(
        "SELECT COUNT(*) AS n FROM recipients WHERE campaign_id = ? AND status = 'pending'",
        (campaign_id,),
    ).fetchone()["n"]
    if pending == 0:
        conn.execute(
            "UPDATE campaigns SET status = 'done', note = NULL, finished_at = ? WHERE id = ?",
            (store.now(), campaign_id),
        )
        return True
    return False


def run_once(max_messages: int | None = None, sleep=time.sleep) -> int:
    """Send up to max_messages for the oldest active campaign.
    Returns how many messages were sent. Safe to call repeatedly."""
    client = get_client()
    with store.db() as conn:
        campaign = conn.execute(
            "SELECT * FROM campaigns WHERE status = 'sending' ORDER BY started_at, id LIMIT 1"
        ).fetchone()
        if campaign is None:
            return 0
        if _finish_if_done(conn, campaign["id"]):
            return 0
        remaining_today = store.daily_limit() - store.sent_last_24h(conn)
        if remaining_today <= 0:
            _set_note(conn, campaign["id"],
                      "Daily limit reached. Sending continues automatically when the 24-hour window frees up.")
            return 0

    batch = remaining_today if max_messages is None else min(max_messages, remaining_today)
    delay = 1.0 / max(store.send_rate(), 0.1)
    sent = 0

    with store.db() as conn:
        rows = conn.execute(
            "SELECT id, phone FROM recipients WHERE campaign_id = ? AND status = 'pending' ORDER BY id LIMIT ?",
            (campaign["id"], batch),
        ).fetchall()
        _set_note(conn, campaign["id"], None)

    for row in rows:
        with store.db() as conn:
            status = conn.execute("SELECT status FROM campaigns WHERE id = ?", (campaign["id"],)).fetchone()["status"]
            if status != "sending":
                break  # paused or cancelled from the web page
            if store.is_suppressed(conn, row["phone"]):
                conn.execute(
                    "UPDATE recipients SET status = 'skipped', error_title = 'Opted out', updated_at = ? WHERE id = ?",
                    (store.now(), row["id"]),
                )
                continue

        wamid, error = None, None
        for attempt in range(MAX_RETRIES):
            try:
                wamid = client.send_template(
                    row["phone"], campaign["template_name"], campaign["language"], campaign["header_media_id"]
                )
                error = None
                break
            except WhatsAppError as exc:
                error = exc
                if exc.fatal:
                    break
                if exc.retryable and attempt < MAX_RETRIES - 1:
                    sleep(5 * (attempt + 1) ** 2)
                    continue
                break
            except Exception as exc:  # network trouble
                error = WhatsAppError("network", str(exc))
                if attempt < MAX_RETRIES - 1:
                    sleep(5 * (attempt + 1) ** 2)

        with store.db() as conn:
            if wamid:
                conn.execute(
                    "UPDATE recipients SET status = 'sent', wamid = ?, sent_at = ?, updated_at = ? WHERE id = ?",
                    (wamid, store.now(), store.now(), row["id"]),
                )
                sent += 1
            elif error is not None and error.fatal:
                # Account, template or token problem: pause so a person can fix it.
                conn.execute(
                    "UPDATE campaigns SET status = 'paused', note = ? WHERE id = ?",
                    (f"Paused by WhatsApp error {error.code}: {error.title}", campaign["id"]),
                )
                log.warning("Campaign %s paused: %s", campaign["id"], error)
                break
            elif error is not None and error.retryable:
                # WhatsApp is throttling us: keep the number pending and try again later.
                _set_note(conn, campaign["id"],
                          f"WhatsApp asked us to slow down ({error.code}). Retrying automatically.")
                break
            else:
                conn.execute(
                    "UPDATE recipients SET status = 'failed', error_code = ?, error_title = ?, updated_at = ? WHERE id = ?",
                    (str(error.code), error.title, store.now(), row["id"]),
                )
        sleep(delay)

    with store.db() as conn:
        if conn.execute("SELECT status FROM campaigns WHERE id = ?", (campaign["id"],)).fetchone()["status"] == "sending":
            _finish_if_done(conn, campaign["id"])
    return sent


class SenderThread(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="whatsapp-sender")
        self.stop_event = threading.Event()

    def run(self):
        while not self.stop_event.is_set():
            try:
                sent = run_once(max_messages=50)
            except Exception:
                log.exception("Sender loop error")
                sent = 0
            # Nothing to do (or daily limit reached): check again shortly.
            if sent == 0:
                self.stop_event.wait(10)

    def stop(self):
        self.stop_event.set()
