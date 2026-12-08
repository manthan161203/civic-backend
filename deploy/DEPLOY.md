# Deploying Civic to one server

Everything runs on one Linux server: the API, the jobs process, PostgreSQL 16, Redis, the admin
console, the mobile web build and Caddy, which serves HTTPS for all three public names. It is sized
for a launch, not for scale: 2 CPUs and 4 GB of memory or more (the Oracle Cloud Always Free ARM
VM, 2 OCPU / 12 GB, fits easily).

| Name | Serves |
|---|---|
| `api.<domain>` | the API (`/api/v1`, `/health/*`, signed `/uploads`) |
| `admin.<domain>` | the admin console (Next.js, a container built from civic-frontend) |
| `app.<domain>` | the mobile app's web build, plus `/privacy` and `/delete-account` for Google Play |

The files in this folder:

| File | What it is |
|---|---|
| `docker-compose.prod.yml` | the override for `docker-compose.yml`: production mode, API on loopback, Caddy, the admin container, off-server backups |
| `Caddyfile` | the three sites and their certificates |
| `production.env.example` | every production setting, with what to put in it |
| `nightly-backup.sh` | the cron job: verified dump and photo archive, then a copy off the server |

Every command below runs on the server, from `~/civic-backend`, with this alias:

```bash
alias dc='docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml'
```

## 1. Prepare the server (once)

Ubuntu 24.04, signed in as `ubuntu` with an SSH key.

```bash
sudo apt update && sudo apt -y full-upgrade
sudo apt -y install ufw fail2ban unattended-upgrades git
# SSH by key only.
sudo sed -i 's/^#\?PasswordAuthentication .*/PasswordAuthentication no/; s/^#\?PermitRootLogin .*/PermitRootLogin no/' /etc/ssh/sshd_config
sudo systemctl restart ssh
# Firewall: SSH and the web only. Docker-published ports bypass ufw, which is why the override
# publishes the API on 127.0.0.1 and the database is bound to loopback.
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw allow 443/udp
sudo ufw --force enable
# 2 GB of swap, so a build cannot run the box out of memory.
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
# Docker Engine with the compose plugin (Compose 2.24.4 or newer).
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu   # then sign out and back in
```

On Oracle Cloud, also open TCP 80 and 443 (and UDP 443) in the VCN's security list. The Ubuntu
image ships its own iptables rules that block them as well; when the sites do not answer, run
`sudo iptables -I INPUT 6 -p tcp -m multiport --dports 80,443 -j ACCEPT && sudo netfilter-persistent save`.

## 2. DNS

Point `api`, `admin` and `app` at the server's public IP with A records. In Cloudflare keep them
**DNS only** (grey cloud): Caddy gets its certificates directly, and the API sees real client
addresses for its rate limits.

## 3. First install

```bash
git clone https://github.com/manthan161203/civic-backend.git ~/civic-backend
git clone https://github.com/manthan161203/civic-frontend.git ~/civic-frontend
cd ~/civic-backend
cp deploy/production.env.example .env && chmod 600 .env
nano .env                       # fill in every <...>; secrets from `openssl rand -hex 32`
mkdir -p credentials && chmod 700 credentials
# From your laptop: scp credentials/firebase-adminsdk.json ubuntu@<server>:civic-backend/credentials/
```

Build the mobile web app that Caddy serves (Node 24 in a throwaway container, so the server needs
no Node install):

```bash
# Only the keys this build needs; sourcing all of .env breaks on values with spaces.
export $(grep -E '^(API_DOMAIN|NEXT_PUBLIC_GOOGLE_[A-Z_]+)=' .env | xargs)
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ~/civic-frontend:/src -w /src \
  -e APP_ENV=production -e EXPO_PUBLIC_API_URL="https://$API_DOMAIN" \
  -e EXPO_PUBLIC_AADHAAR_ENABLED=false \
  -e EXPO_PUBLIC_GOOGLE_MAPS_WEB_API_KEY="$NEXT_PUBLIC_GOOGLE_MAPS_API_KEY" \
  -e EXPO_PUBLIC_GOOGLE_MAPS_MAP_ID="$NEXT_PUBLIC_GOOGLE_MAPS_MAP_ID" \
  -e EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID="$NEXT_PUBLIC_GOOGLE_CLIENT_ID" \
  node:24.23-bookworm-slim sh -c 'npm ci --no-audit --no-fund && npm run build:web --workspace mobile'
ls ~/civic-frontend/mobile/dist   # index.html, privacy.html, delete-account.html, _expo/
```

Before the first build, replace `support@YOUR-DOMAIN` in `mobile/public/privacy.html` and
`mobile/public/delete-account.html` with your support address: Google Play shows both pages.

Then start everything. `migrate` runs first on its own and the API waits for it:

```bash
dc build
dc up -d
dc run --rm api python scripts/seed_locations.py                  # districts, talukas, wards; safe to re-run
dc ps                                                              # all healthy
curl -fsS http://127.0.0.1:8000/health/ready
curl -fsS https://api.<domain>/health/ready
dc logs api | grep "Configuration validated"                      # environment=production
```

If the API exits at once, `dc logs api` lists every unsafe setting together; fix them in `.env`
and run `dc up -d` again. Never loosen `validate_settings` to make it start.

## 4. The first admin

`POST /api/v1/setup/admin` needs `SETUP_TOKEN` while no admin exists:

```bash
curl -fsS -X POST https://api.<domain>/api/v1/setup/admin \
  -H 'Content-Type: application/json' -H "X-Setup-Token: <SETUP_TOKEN>" \
  -d '{"phone": "+91XXXXXXXXXX", "name": "State Admin"}'
```

Sign-in codes go by email until SMS is set up, and the setup call records no email. Add yours to
the account once. Signing in with the emailed code then proves the address:

```bash
dc exec db psql -U civic -d civic -c \
  "UPDATE users SET email = '<you@example.com>' WHERE phone = '+91XXXXXXXXXX' AND role = 'admin';"
```

Then open `https://admin.<domain>`, sign in with the phone number, and enter the code from your
email. That sign-in marks the address verified, so "Sign in with Google" with the same address
works from then on as well.

## 5. Backups

```bash
crontab -e
30 2 * * * /home/ubuntu/civic-backend/deploy/nightly-backup.sh >> /home/ubuntu/civic-backup.log 2>&1
```

Each night this writes a verified dump and a photo archive into the `backups` volume (14 days are
kept), then copies them to the bucket in `OFFSITE_S3_*` and removes copies there older than
`OFFSITE_RETENTION_DAYS`. Run it once by hand after the install, check the bucket, then practise a
restore into a scratch database as [RESTORE.md](../RESTORE.md) describes.

## 6. Updating

```bash
cd ~/civic-backend && git pull --ff-only
cd ~/civic-frontend && git pull --ff-only   # and rebuild the mobile web app (section 3) when it changed
cd ~/civic-backend
dc build
dc up -d          # migrate runs before the API and jobs restart
dc ps && curl -fsS https://api.<domain>/health/ready
```

Take a backup first when the update has a migration (`deploy/nightly-backup.sh`). Several
migrations cannot be undone, so a bad migration is rolled back by restoring that backup
(RESTORE.md). To roll back code with no migration: `git checkout <previous commit>`, then
`dc build && dc up -d`.

## 7. Logs and checks

```bash
dc logs -f --tail 200 api        # also jobs, admin, caddy, db
dc ps                            # health of each container
df -h && docker system df        # disk; `docker image prune` after updates
```

Errors go to Sentry. An uptime monitor (UptimeRobot, free) on `https://api.<domain>/health/ready`
emails you when the API stops answering.

## Limits to keep in mind

- Gmail sends about 500 emails a day. Switch `SMTP_*` to a transactional provider before that fills.
- Geocoding uses the free OpenStreetMap service: one lookup a second, cached for 30 days.
- No SMS until DLT registration and MSG91 (`~/civic-tasks-for-me/01`, step 5): codes go by email,
  issue status texts are not sent, and phone-number changes are refused.
- Aadhaar sign-in is off (`AADHAAR_ENABLED=false`).
