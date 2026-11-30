# EVGoBus WhatsApp sender

A small web tool for the EVGoBus team to send one WhatsApp message (offers, new routes) to opted-in travellers from an Excel sheet. It uses the **official WhatsApp Cloud API**, so the number stays in good standing as long as travellers have opted in.

## What it does

- **Team login.** Only people you add can use it.
- **Excel upload.** Accepts .xlsx or .csv. It finds the Mobile or Phone column, adds +91 to 10-digit numbers, and removes duplicates, invalid numbers and anyone on the opt-out list. You see a summary before anything is sent.
- **Approved templates only.** Pick an approved template from WhatsApp Manager and attach the image for this campaign.
- **Send a test** to your own phone first.
- **Paced sending.** Stays under the daily limit set on the Settings page and carries on the next day if needed. Runs in the background, and you can pause, resume or cancel.
- **Delivery report.** Shows sent, delivered, read and failed, with the reason for failures. Download it as Excel.
- **Opt-outs.** A traveller who replies STOP or taps "Stop offers" is never messaged again. Replying START brings them back. You can also add numbers by hand.

## Try it in test mode

Test mode is on when no WhatsApp token is set. Nothing is really sent.

```bash
pip install -r requirements.txt
cp .env.example .env    # set SECRET_KEY, ADMIN_EMAIL and ADMIN_PASSWORD
uvicorn app.main:app --port 8000
```

Open http://localhost:8000 and log in with ADMIN_EMAIL and ADMIN_PASSWORD.

## Go live

1. Finish step 1 of the setup guide: business verification, the number, and approved templates.
2. Fill in `.env`:
   - `WHATSAPP_TOKEN`: the permanent System User token. Never commit this file.
   - `WHATSAPP_PHONE_NUMBER_ID` and `WHATSAPP_BUSINESS_ACCOUNT_ID`: from the developer app under WhatsApp, then API Setup.
   - `WHATSAPP_APP_SECRET`: from App settings, then Basic.
   - `WHATSAPP_VERIFY_TOKEN`: any random string.
   - `SECURE_COOKIES=1` once the site is on HTTPS.
3. Deploy the tool on a server with HTTPS (Docker below).
4. In the developer app, open WhatsApp, then Configuration, then Webhook. Set the callback URL to `https://<your-domain>/webhook` with the same verify token, then subscribe to the **messages** field. This is what brings in delivery reports and STOP replies.
5. On the tool's Settings page, set the daily limit to your current tier in WhatsApp Manager. Raise it when Meta raises your tier.
6. Send a pilot to about 500 travellers, check the report and the quality rating in WhatsApp Manager, then send to the full list.

## Deploy with Docker

```bash
cp .env.example .env   # fill it in
docker compose up -d --build
```

The data (SQLite database and images) lives in `./data`. Back it up. Put the app behind a reverse proxy with HTTPS, such as Caddy or Nginx. Run **one** worker only, because the sender runs inside the web process.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

## Layout

| Path | What it does |
| --- | --- |
| `app/main.py` | Web pages and the webhook endpoint |
| `app/excel.py`, `app/phones.py` | Reading sheets and cleaning numbers |
| `app/sender.py` | Background sender: pacing, daily limit, retries |
| `app/whatsapp.py` | WhatsApp Cloud API client, plus the test-mode client |
| `app/webhook.py` | Delivery statuses and STOP or START replies |
| `app/db.py` | SQLite tables |
