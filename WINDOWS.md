# Run on a Windows desktop

The tool runs on your PC and you use it at http://localhost:8000. A free Cloudflare Tunnel lets WhatsApp deliver delivery reports and STOP replies to `https://wa.evgo.earth/webhook`. Nothing else is reachable from the internet: in desktop mode the tool's pages only open on this PC.

You need about 30 minutes for the first setup.

## 1. Install Python

1. Download Python 3.12 or newer from https://www.python.org/downloads/windows/.
2. Run the installer and tick **Add python.exe to PATH** on the first screen.

## 2. Get the tool

1. On GitHub, open the repository, click **Code**, then **Download ZIP**.
2. Extract it to a simple folder, such as `C:\EVGoBus-WhatsApp`.

## 3. First start

1. Double-click `start.bat`. The first run sets things up, then opens a settings file called `.env` in Notepad.
2. Fill in at least `ADMIN_EMAIL` and `ADMIN_PASSWORD` (8 or more characters). These are your login. Leave the WhatsApp lines empty for now to try the tool in test mode, where nothing is sent.
3. Save, close Notepad, and double-click `start.bat` again. Your browser opens the tool.

Keep the black window open while you use the tool. Closing it stops sending, and sending resumes from where it stopped when you start it again.

## 4. Connect WhatsApp

When step 1 of the setup guide is done, open `.env` in Notepad and fill in `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_BUSINESS_ACCOUNT_ID`, `WHATSAPP_APP_SECRET` and a random `WHATSAPP_VERIFY_TOKEN`. Then restart `start.bat`. The yellow "Test mode" banner goes away.

## 5. Set up the Cloudflare Tunnel (once)

**a. Put evgo.earth on Cloudflare** (skip this if it already is).
1. Create a free account at cloudflare.com and choose **Add a domain**: `evgo.earth`, Free plan.
2. Cloudflare copies your existing DNS records. **Check that your website and email records are all there** before going on.
3. At the company where you bought evgo.earth, replace the nameservers with the two Cloudflare gives you. This can take a few hours to take effect.

**b. Create the tunnel.**
1. In the Cloudflare dashboard, open **Zero Trust**, then **Networks**, then **Tunnels**, and choose **Create a tunnel**. Pick **Cloudflared**, name it `evgobus-wa`, and choose **Windows**.
2. Download and install cloudflared from that page. Then open **Command Prompt as administrator** and paste the `cloudflared.exe service install …` command it shows. This runs the tunnel in the background and starts it with Windows.
3. Under **Public hostname**, set subdomain `wa`, domain `evgo.earth`, service type `HTTP` and URL `localhost:8000`. Save.
4. Check it works. With `start.bat` running, open https://wa.evgo.earth/healthz on your phone. It should say `"ok":true`. Opening https://wa.evgo.earth itself should say "Not found", because the tool stays private to your PC.

**c. Point WhatsApp at it.** In the Meta developer app, open **WhatsApp**, then **Configuration**, then **Webhook**:
- Callback URL: `https://wa.evgo.earth/webhook`
- Verify token: the same `WHATSAPP_VERIFY_TOKEN` as in `.env`
- Click **Verify and save**, then **Subscribe** to the `messages` field.

## Keep it running

- **Stop the PC from sleeping:** go to Settings, System, Power, then Screen and sleep. Set "When plugged in, put my device to sleep after" to **Never**.
- **Start the tool with Windows (optional):** press Win+R, type `shell:startup`, and press Enter. Then right-click `start.bat`, choose Show more options, Create shortcut, and move the shortcut into that folder.
- **If the PC was off:** WhatsApp keeps retrying delivery reports and STOP replies for several days, so they arrive once the tool is back on.

## Back up

Everything lives in the `data` folder next to `start.bat`: campaigns, reports and the opt-out list. Copy it somewhere safe now and then, especially the opt-out list. Also keep `.env` somewhere private, because it holds your WhatsApp token.

## Update to a new version

Download the new ZIP and extract it over the old folder, keeping `data` and `.env`. Then run `start.bat`.
