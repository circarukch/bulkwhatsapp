"""EVGoBus WhatsApp sender: web pages and the WhatsApp webhook."""
import io
import json
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl import Workbook
from starlette.middleware.sessions import SessionMiddleware

from . import auth, webhook
from . import db as store
from .config import settings
from .excel import SheetError, parse_sheet
from .phones import normalize
from .sender import SenderThread
from .whatsapp import WhatsAppError, get_client

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("app")

APP_DIR = Path(__file__).resolve().parent
ALLOWED_IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_SHEET_BYTES = 20 * 1024 * 1024


def _bootstrap_admin() -> None:
    if not (settings.admin_email and settings.admin_password):
        return
    with store.db() as conn:
        has_users = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
    if not has_users:
        auth.create_user(settings.admin_email, "Admin", settings.admin_password)
        log.info("Created first user %s", settings.admin_email)


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init_db()
    _bootstrap_admin()
    worker = None
    if settings.start_worker:
        worker = SenderThread()
        worker.start()
    yield
    if worker:
        worker.stop()


app = FastAPI(title="EVGoBus WhatsApp", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    same_site="lax",
    https_only=settings.secure_cookies,
    max_age=60 * 60 * 12,
)
PUBLIC_PATHS = {"/webhook", "/healthz"}
PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "x-real-ip", "forwarded")


@app.middleware("http")
async def local_only_guard(request: Request, call_next):
    """In desktop mode, anything that arrives through the tunnel (which adds
    proxy headers) may only reach the webhook. The tool itself stays private."""
    if settings.local_only and request.url.path not in PUBLIC_PATHS:
        client = request.client.host if request.client else ""
        proxied = any(h in request.headers for h in PROXY_HEADERS)
        if proxied or client not in ("127.0.0.1", "::1", "localhost", "testclient"):
            return PlainTextResponse("Not found", status_code=404)
    return await call_next(request)


app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")


# ---- helpers ---------------------------------------------------------------

class LoginRequired(Exception):
    pass


@app.exception_handler(LoginRequired)
async def _login_redirect(request: Request, exc: LoginRequired):
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request) -> dict:
    user = request.session.get("user")
    if not user:
        raise LoginRequired()
    return user


def check_csrf(request: Request, token: str | None) -> None:
    if not auth.csrf_ok(request.session, token):
        raise HTTPException(400, "Form expired. Go back, reload the page and try again.")


def render(request: Request, name: str, **context) -> HTMLResponse:
    context.update(
        user=request.session.get("user"),
        csrf=auth.csrf_token(request.session),
        dry_run=settings.dry_run,
        flash=request.session.pop("flash", None),
    )
    return templates.TemplateResponse(request, name, context)


def flash(request: Request, message: str, kind: str = "ok") -> None:
    request.session["flash"] = {"message": message, "kind": kind}


def approved_templates() -> tuple[list[dict], str | None]:
    """Approved marketing/utility templates for the dropdown."""
    try:
        items = get_client().list_templates()
    except WhatsAppError as exc:
        return [], f"Could not load templates from WhatsApp ({exc.code}: {exc.title})."
    except Exception as exc:
        return [], f"Could not reach WhatsApp to load templates: {exc}"
    result = []
    for t in items:
        if t.get("status") != "APPROVED":
            continue
        header = next((c for c in t.get("components", []) if c.get("type") == "HEADER"), None)
        result.append({
            "name": t["name"],
            "language": t.get("language", "en"),
            "category": t.get("category", ""),
            "needs_image": bool(header and header.get("format") == "IMAGE"),
        })
    return result, None


def xlsx_response(filename: str, header: list[str], rows) -> StreamingResponse:
    wb = Workbook()
    ws = wb.active
    ws.append(header)
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---- login -------------------------------------------------------------------

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), csrf: str = Form(None)):
    check_csrf(request, csrf)
    user = auth.authenticate(email, password)
    if not user:
        flash(request, "Wrong email or password.", "error")
        return RedirectResponse("/login", status_code=303)
    request.session.clear()
    request.session["user"] = {"id": user["id"], "email": user["email"], "name": user["name"]}
    return RedirectResponse("/", status_code=303)


@app.post("/logout")
def logout(request: Request, csrf: str = Form(None)):
    check_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---- campaigns ---------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    current_user(request)
    with store.db() as conn:
        campaigns = conn.execute("SELECT * FROM campaigns ORDER BY id DESC LIMIT 100").fetchall()
        rows = [dict(c, counts=store.campaign_counts(conn, c["id"])) for c in campaigns]
        used = store.sent_last_24h(conn)
    return render(request, "home.html", campaigns=rows, used=used, limit=store.daily_limit())


@app.get("/campaigns/new", response_class=HTMLResponse)
def new_campaign_page(request: Request):
    current_user(request)
    tpl, error = approved_templates()
    return render(request, "new_campaign.html", templates_list=tpl, templates_error=error)


@app.post("/campaigns")
async def create_campaign(
    request: Request,
    name: str = Form(...),
    template: str = Form(...),
    sheet: UploadFile = File(...),
    image: UploadFile | None = File(None),
    csrf: str = Form(None),
):
    user = current_user(request)
    check_csrf(request, csrf)

    template_name, _, language = template.partition("|")
    language = language or "en"
    if not template_name:
        flash(request, "Choose a template.", "error")
        return RedirectResponse("/campaigns/new", status_code=303)

    content = await sheet.read()
    if len(content) > MAX_SHEET_BYTES:
        flash(request, "The sheet is larger than 20 MB.", "error")
        return RedirectResponse("/campaigns/new", status_code=303)
    try:
        parsed = parse_sheet(sheet.filename or "", content, settings.default_country_code)
    except SheetError as exc:
        flash(request, str(exc), "error")
        return RedirectResponse("/campaigns/new", status_code=303)

    image_name = None
    if image is not None and image.filename:
        data = await image.read()
        ext = ALLOWED_IMAGE_TYPES.get(image.content_type or "")
        if not ext:
            flash(request, "The image must be a JPG or PNG.", "error")
            return RedirectResponse("/campaigns/new", status_code=303)
        if len(data) > MAX_IMAGE_BYTES:
            flash(request, "The image must be 5 MB or smaller.", "error")
            return RedirectResponse("/campaigns/new", status_code=303)
        image_name = secrets.token_hex(8) + ext
        (settings.upload_dir / image_name).write_bytes(data)

    with store.db() as conn:
        cur = conn.execute(
            "INSERT INTO campaigns (name, template_name, language, header_image, source_file, status,"
            " created_by, created_at, rows_read, invalid_count, duplicate_count)"
            " VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)",
            (name.strip() or "Untitled", template_name, language, image_name, sheet.filename,
             user["email"], store.now(), parsed.rows_read, len(parsed.rejected), parsed.duplicates),
        )
        campaign_id = cur.lastrowid
        suppressed = 0
        to_insert = []
        for phone in parsed.phones:
            if store.is_suppressed(conn, phone):
                suppressed += 1
            else:
                to_insert.append((campaign_id, phone))
        conn.executemany("INSERT INTO recipients (campaign_id, phone) VALUES (?, ?)", to_insert)
        conn.executemany(
            "INSERT INTO rejected_rows (campaign_id, row_number, value, reason) VALUES (?, ?, ?, ?)",
            [(campaign_id, r, v, reason) for r, v, reason in parsed.rejected],
        )
        conn.execute("UPDATE campaigns SET suppressed_count = ? WHERE id = ?", (suppressed, campaign_id))
    return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)


def _load_campaign(conn, campaign_id: int):
    campaign = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    if campaign is None:
        raise HTTPException(404, "Campaign not found")
    return campaign


@app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
def campaign_page(request: Request, campaign_id: int):
    current_user(request)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
        counts = store.campaign_counts(conn, campaign_id)
        errors = conn.execute(
            "SELECT error_code, error_title, COUNT(*) AS n FROM recipients"
            " WHERE campaign_id = ? AND status IN ('failed', 'skipped')"
            " GROUP BY error_code, error_title ORDER BY n DESC LIMIT 10",
            (campaign_id,),
        ).fetchall()
        used = store.sent_last_24h(conn)
    limit = store.daily_limit()
    days = None
    if counts["pending"] and limit:
        days = -(-counts["pending"] // limit)
    return render(request, "campaign.html", c=campaign, counts=counts, errors=errors,
                  used=used, limit=limit, days=days)


@app.get("/campaigns/{campaign_id}/stats")
def campaign_stats(request: Request, campaign_id: int):
    current_user(request)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
        counts = store.campaign_counts(conn, campaign_id)
    return JSONResponse({"status": campaign["status"], "note": campaign["note"], "counts": counts})


@app.get("/campaigns/{campaign_id}/image")
def campaign_image(request: Request, campaign_id: int):
    current_user(request)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
    if not campaign["header_image"]:
        raise HTTPException(404)
    path = settings.upload_dir / campaign["header_image"]
    media = "image/png" if path.suffix == ".png" else "image/jpeg"
    return StreamingResponse(path.open("rb"), media_type=media)


def _ensure_media(conn, campaign) -> str | None:
    """Upload the header image to WhatsApp once, just before sending."""
    if not campaign["header_image"]:
        return None
    if campaign["header_media_id"]:
        return campaign["header_media_id"]
    media_id = get_client().upload_media(settings.upload_dir / campaign["header_image"])
    conn.execute("UPDATE campaigns SET header_media_id = ? WHERE id = ?", (media_id, campaign["id"]))
    return media_id


@app.post("/campaigns/{campaign_id}/test")
def send_test(request: Request, campaign_id: int, phone: str = Form(...), csrf: str = Form(None)):
    current_user(request)
    check_csrf(request, csrf)
    number, reason = normalize(phone, settings.default_country_code)
    if not number:
        flash(request, f"Test number is not valid: {reason}.", "error")
        return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
        try:
            media_id = _ensure_media(conn, campaign)
            get_client().send_template(number, campaign["template_name"], campaign["language"], media_id)
        except WhatsAppError as exc:
            flash(request, f"WhatsApp refused the test message ({exc.code}): {exc.title}", "error")
            return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)
    flash(request, f"Test message sent to +{number}." + (" (Test mode: nothing was really sent.)" if settings.dry_run else ""))
    return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)


@app.post("/campaigns/{campaign_id}/action")
def campaign_action(request: Request, campaign_id: int, action: str = Form(...), csrf: str = Form(None)):
    current_user(request)
    check_csrf(request, csrf)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
        status = campaign["status"]
        if action in ("start", "resume") and status in ("draft", "paused"):
            try:
                _ensure_media(conn, campaign)
            except WhatsAppError as exc:
                flash(request, f"Could not upload the image to WhatsApp ({exc.code}): {exc.title}", "error")
                return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)
            conn.execute(
                "UPDATE campaigns SET status = 'sending', note = NULL, started_at = COALESCE(started_at, ?) WHERE id = ?",
                (store.now(), campaign_id),
            )
            flash(request, "Sending started. You can close this page; it keeps going in the background.")
        elif action == "pause" and status == "sending":
            conn.execute("UPDATE campaigns SET status = 'paused', note = 'Paused by a team member.' WHERE id = ?", (campaign_id,))
            flash(request, "Paused. Press Resume to continue from where it stopped.")
        elif action == "cancel" and status in ("draft", "sending", "paused"):
            conn.execute(
                "UPDATE campaigns SET status = 'cancelled', note = NULL, finished_at = ? WHERE id = ?",
                (store.now(), campaign_id),
            )
            conn.execute(
                "UPDATE recipients SET status = 'skipped', error_title = 'Campaign cancelled', updated_at = ?"
                " WHERE campaign_id = ? AND status = 'pending'",
                (store.now(), campaign_id),
            )
            flash(request, "Campaign cancelled. Numbers not yet sent were skipped.")
        else:
            flash(request, "That action isn't possible right now.", "error")
    return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)


@app.get("/campaigns/{campaign_id}/report.xlsx")
def campaign_report(request: Request, campaign_id: int):
    current_user(request)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
        rows = conn.execute(
            "SELECT '+' || phone, status, error_code, error_title, sent_at, updated_at"
            " FROM recipients WHERE campaign_id = ? ORDER BY id",
            (campaign_id,),
        ).fetchall()
    return xlsx_response(
        f"campaign-{campaign['id']}-report.xlsx",
        ["Phone", "Status", "Error code", "Error", "Sent at (UTC)", "Last update (UTC)"],
        rows,
    )


@app.get("/campaigns/{campaign_id}/rejected.xlsx")
def campaign_rejected(request: Request, campaign_id: int):
    current_user(request)
    with store.db() as conn:
        campaign = _load_campaign(conn, campaign_id)
        rows = conn.execute(
            "SELECT row_number, value, reason FROM rejected_rows WHERE campaign_id = ? ORDER BY row_number",
            (campaign_id,),
        ).fetchall()
    return xlsx_response(f"campaign-{campaign['id']}-rejected.xlsx", ["Row in sheet", "Value", "Problem"], rows)


# ---- opt-out list ------------------------------------------------------------

@app.get("/optouts", response_class=HTMLResponse)
def optouts_page(request: Request, q: str = Query("")):
    current_user(request)
    with store.db() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM suppressions").fetchone()["n"]
        if q:
            digits = "".join(ch for ch in q if ch.isdigit())
            rows = conn.execute(
                "SELECT * FROM suppressions WHERE phone LIKE ? ORDER BY created_at DESC LIMIT 200",
                (f"%{digits}%",),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM suppressions ORDER BY created_at DESC LIMIT 200").fetchall()
    return render(request, "optouts.html", rows=rows, total=total, q=q)


@app.post("/optouts")
def add_optout(request: Request, phone: str = Form(...), csrf: str = Form(None)):
    user = current_user(request)
    check_csrf(request, csrf)
    number, reason = normalize(phone, settings.default_country_code)
    if not number:
        flash(request, f"Not a valid number: {reason}.", "error")
    else:
        with store.db() as conn:
            store.suppress(conn, number, f"Added by {user['email']}", "manual")
        flash(request, f"+{number} won't receive future messages.")
    return RedirectResponse("/optouts", status_code=303)


@app.post("/optouts/remove")
def remove_optout(request: Request, phone: str = Form(...), csrf: str = Form(None)):
    current_user(request)
    check_csrf(request, csrf)
    with store.db() as conn:
        store.unsuppress(conn, phone)
    flash(request, f"+{phone} removed from the opt-out list. Only do this if they asked to rejoin.")
    return RedirectResponse("/optouts", status_code=303)


@app.get("/optouts.xlsx")
def optouts_download(request: Request):
    current_user(request)
    with store.db() as conn:
        rows = conn.execute(
            "SELECT '+' || phone, reason, source, created_at FROM suppressions ORDER BY created_at DESC"
        ).fetchall()
    return xlsx_response("opt-outs.xlsx", ["Phone", "Reason", "Source", "Added (UTC)"], rows)


# ---- settings and team ---------------------------------------------------------

@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    current_user(request)
    with store.db() as conn:
        users = conn.execute("SELECT email, name, created_at FROM users ORDER BY id").fetchall()
        used = store.sent_last_24h(conn)
    return render(
        request, "settings.html", users=users, used=used,
        limit=store.daily_limit(), rate=store.send_rate(), s=settings,
        webhook_url=(f"https://{settings.domain}" if settings.domain else str(request.base_url).rstrip("/")) + "/webhook",
    )


@app.post("/settings")
def save_settings(request: Request, daily_limit: int = Form(...), send_rate: float = Form(...), csrf: str = Form(None)):
    current_user(request)
    check_csrf(request, csrf)
    if daily_limit < 1 or not 0.1 <= send_rate <= 50:
        flash(request, "Daily limit must be at least 1 and the rate between 0.1 and 50 per second.", "error")
    else:
        store.set_setting("daily_limit", daily_limit)
        store.set_setting("send_rate", send_rate)
        flash(request, "Settings saved.")
    return RedirectResponse("/settings", status_code=303)


@app.post("/users")
def add_user(request: Request, email: str = Form(...), name: str = Form(""), password: str = Form(...), csrf: str = Form(None)):
    current_user(request)
    check_csrf(request, csrf)
    try:
        auth.create_user(email, name, password)
        flash(request, f"{email} can now log in.")
    except ValueError as exc:
        flash(request, str(exc), "error")
    except Exception:
        flash(request, "That email already has a login.", "error")
    return RedirectResponse("/settings", status_code=303)


# ---- WhatsApp webhook ------------------------------------------------------------

@app.get("/webhook")
def webhook_verify(
    mode: str = Query(None, alias="hub.mode"),
    token: str = Query(None, alias="hub.verify_token"),
    challenge: str = Query(None, alias="hub.challenge"),
):
    if mode == "subscribe" and settings.wa_verify_token and token == settings.wa_verify_token:
        return PlainTextResponse(challenge or "")
    raise HTTPException(403, "Verification failed")


@app.post("/webhook")
async def webhook_receive(request: Request):
    body = await request.body()
    if not settings.wa_app_secret and not settings.dry_run:
        raise HTTPException(403, "Set WHATSAPP_APP_SECRET to accept webhooks")
    if not webhook.valid_signature(settings.wa_app_secret, body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(403, "Bad signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Bad JSON")
    result = webhook.process(payload)
    if result["opted_out"]:
        log.info("Webhook: %s opt-outs", result["opted_out"])
    return {"ok": True}


@app.get("/healthz")
def health():
    return {"ok": True, "dry_run": settings.dry_run}
