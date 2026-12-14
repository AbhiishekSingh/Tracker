# Q1SSL Project Tracker — deploy on the Hostinger VPS (46.202.164.88)

What you get: the tracker website with team sign-in, live updates for everyone, a full change history, and a
**Claude connector** so any claude.ai chat can read and update the tracker. Changes from Claude appear on
everyone's screen within a second.

It follows the same pattern as VBC and StealX: FastAPI under systemd on `127.0.0.1:8030`, nginx in front,
PostgreSQL on the same box. Port 8030 is not used by your other apps (8000, 8010, 8020, 8080, 8088, 7130, 8446).

## 0. You need a subdomain first

Claude can only connect to a real **HTTPS** address, not an IP or a self-signed certificate. In Cloudflare add an
`A` record such as `tracker.q1ssl.com → 46.202.164.88` (DNS only / grey cloud while getting the certificate).
Below, replace `tracker.q1ssl.com` with yours.

## 1. Get the code from GitHub and create a service user

Keep the repository **private** (`.gitignore` already keeps `.env` and the database out of git).

```bash
sudo adduser --system --group --no-create-home q1tracker
sudo git clone https://github.com/<your-account>/q1-tracker.git /var/www/q1-tracker
sudo chown -R q1tracker:q1tracker /var/www/q1-tracker
```

## 2. Database

```bash
sudo -u postgres psql -c "CREATE USER q1tracker WITH PASSWORD '<strong password>';"
sudo -u postgres psql -c "CREATE DATABASE q1tracker OWNER q1tracker;"
```

## 3. Python environment and settings

```bash
cd /var/www/q1-tracker/backend
sudo -u q1tracker python3 -m venv .venv
sudo -u q1tracker .venv/bin/pip install -r requirements.txt
sudo -u q1tracker cp .env.example .env
sudo -u q1tracker .venv/bin/python -m app.cli new-secret   # run twice: one for SECRET_KEY, one for MCP_TOKEN
sudo -u q1tracker nano .env    # fill DATABASE_URL password, SECRET_KEY, MCP_TOKEN, PUBLIC_URL, ALLOWED_HOSTS
sudo chmod 640 .env
```

## 4. Create your admin login

```bash
cd /var/www/q1-tracker/backend
sudo -u q1tracker .venv/bin/python -m app.cli create-user --email urvish@q1ssl.com --name "Urvish" --role admin
```

## 5. Start the service

```bash
sudo cp /var/www/q1-tracker/deploy/q1-tracker.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now q1-tracker
curl -s http://127.0.0.1:8030/healthz     # → {"ok":true}
```

## 6. nginx and HTTPS

```bash
sudo certbot certonly --nginx -d tracker.q1ssl.com        # certificate first
sudo cp /var/www/q1-tracker/deploy/nginx-q1-tracker.conf /etc/nginx/sites-available/q1-tracker.conf
# edit server_name / certificate paths if your subdomain differs
sudo ln -s /etc/nginx/sites-available/q1-tracker.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

Open `https://tracker.q1ssl.com` and sign in.

## 7. Move your data across

1. Open the current tracker on claude.ai → **Settings → Copy all data (for self-hosting)**.
2. On your new site → click your name (top right) → **Import data** → paste → **Import**.

## 8. Connect Claude

1. On your site, click your name → **Connect Claude** → **Copy** the connector URL.
2. In claude.ai: **Settings → Connectors → Add custom connector**, name it *Q1SSL Tracker*, paste the URL, save.
3. Turn the connector on in a chat (or in each Claude Project) and say e.g.
   *"Tracker: VBC — FinAGG production key received, 403 fixed, deployed fd4bc9d today."*
   Claude finds the rows, updates them, and tells you what changed. Everyone with the site open sees it live.

The connector URL contains a secret token: anyone who has it can change the tracker. Don't post it in chats or
tickets. To revoke it, put a new `TRACKER_MCP_TOKEN` in `.env`, `sudo systemctl restart q1-tracker`, and update the
connector URL in claude.ai.

## Team access

Click your name → **Team**: add people as **Editor** (can edit) or **Viewer** (read only) with a temporary password
and send it to them privately. They can change it under **Your account**. **Disable** signs a person out everywhere.

## Updating the app later

```bash
cd /var/www/q1-tracker
sudo -u q1tracker git pull
sudo -u q1tracker backend/.venv/bin/pip install -r backend/requirements.txt
sudo systemctl restart q1-tracker
```

## Backups

All data is in the `q1tracker` PostgreSQL database (tables `projects`, `items`, `changes`, `users`). Add it to your
existing dump job, e.g. `pg_dump q1tracker | gzip > /root/backups/q1tracker-$(date +%F).sql.gz`.

## Security notes

- Passwords are hashed with Argon2; sessions are signed, HTTP-only, Secure, SameSite=Strict cookies.
- Sign-in is limited to 10 failed attempts per IP per 15 minutes.
- Every change (by a person or by Claude) is kept in the `changes` table with before/after values.
- The Credentials section refuses values that look like passwords or private keys; store only key names and the
  vault location.
- The app refuses to start in production without a 32+ character `TRACKER_MCP_TOKEN` or with insecure cookies.
