# Deploying Civic to one server

Everything runs on one Linux server: the API, the jobs process, PostgreSQL 16, Redis, the admin
console, the mobile web app and Caddy, which serves HTTPS for all three public names. The
reference server is a Hostinger KVM 2 in India (2 vCPU, 8 GB, 100 GB NVMe, Ubuntu 24.04); the
memory limits in `production.env.example` are sized for it.

| Name | Serves |
|---|---|
| `api.<domain>` | the API (`/api/v1`, `/health/*`, signed `/uploads`) |
| `admin.<domain>` | the admin console (the `civic-admin` image) |
| `app.<domain>` | the mobile app's web build (the `civic-web` image); its old `/privacy` and `/delete-account` addresses redirect to the website's |

The files in this folder:

| File | What it is |
|---|---|
| `docker-compose.prod.yml` | the override for `docker-compose.yml`: release images, Postgres sized for 8 GB, API on loopback, Caddy, off-server backups |
| `compose.sh` | `docker compose` with the production files, `.env` and the release versions; every command below uses it |
| `release.sh` | one release: pull, back up, migrate, switch, check health, roll back if unhealthy |
| `ssh-release.sh` | the only command GitHub's deploy key may run |
| `Caddyfile` | the three sites and their certificates |
| `production.env.example` | every production setting, with what to put in it |
| `nightly-backup.sh` | the cron job: verified dump and photo archive, then a copy off the server |

## How a release works

1. Two long-lived branches, both protected (changes only through a pull request with green CI):
   `development` (the default; every feature branch starts from it and merges back into it) and
   `production` (what is live). A release is a pull request from `development` to `production`;
   once CI is green and it is merged, tag `production`:
   `git switch production && git pull && git tag v1.2.0 && git push origin v1.2.0`.
2. The tag starts the **Release** workflow of that repository. It builds the image and pushes it
   to GHCR (`ghcr.io/manthan161203/civic-backend`, or `civic-admin` and `civic-web` for the
   frontend).
3. The deploy job waits for approval in the GitHub `production` environment. Once approved, it
   connects as `deploy` with the deploy key and sends `backend v1.2.0`. On the server,
   `ssh-release.sh` checks out that tag (backend only) and runs `release.sh`. One release runs at
   a time: both scripts take `deploy/.release.lock` with `flock` (from before the checkout until
   the release ends), so a second approved release waits up to 30 minutes for the first.
4. `release.sh` pulls the new images first; nothing running changes if a pull fails. For the
   backend it then takes a backup and runs the migration; a failed migration also leaves the
   running release untouched. It switches the containers, waits up to 2.5 minutes for
   `/health/ready`, the admin console and the web app, and records the release as the last good
   one. If the new release is unhealthy it starts the previous versions again and the job fails.

The backend and the frontend are released separately, each with its own tags. The very first
release has to set both (section 4).

**Migrations must work with the previous release's code.** A rollback starts the previous code
against the new schema, so a release only adds (columns, tables, indexes); dropping or renaming
happens in a later release, once no running code uses the old shape.

## 1. Prepare the server (once)

In Hostinger's hPanel: VPS → the server → **OS & Panel** → Ubuntu 24.04 (plain, no control
panel), and add your SSH public key. Under **Security → Firewall**, create a firewall that allows
TCP 22, 80 and 443 and drops the rest, and attach it to the server.

Then, signed in as root with your key:

```bash
apt update && apt -y full-upgrade
apt -y install ufw fail2ban unattended-upgrades git curl
dpkg-reconfigure -f noninteractive unattended-upgrades
# A user for everything Civic. Docker group membership is equivalent to root on this machine,
# which is why its SSH logins are key-only and the deploy key is restricted to one command.
adduser --disabled-password --gecos "" deploy
install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
cp /root/.ssh/authorized_keys /home/deploy/.ssh/authorized_keys     # your own key
chown deploy:deploy /home/deploy/.ssh/authorized_keys && chmod 600 /home/deploy/.ssh/authorized_keys
# SSH by key only, no root login.
sed -i 's/^#\?PasswordAuthentication .*/PasswordAuthentication no/; s/^#\?PermitRootLogin .*/PermitRootLogin no/' /etc/ssh/sshd_config
systemctl restart ssh
# Firewall on the server as well. Docker-published ports bypass ufw, which is why the override
# publishes the API on 127.0.0.1 and the database is bound to loopback.
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp
ufw --force enable
# 2 GB of swap as a safety margin.
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
# Docker Engine with the compose plugin (Compose 2.24.4 or newer).
curl -fsSL https://get.docker.com | sh
usermod -aG docker deploy
```

Check that `ssh deploy@<server>` works before closing the root session. From then on, sign in as
`deploy`.

The **GitHub deploy key** is a separate key pair, generated for this purpose only. Its public half
goes into `/home/deploy/.ssh/authorized_keys` behind a forced command, so it can do nothing but
release a published tag:

```bash
restrict,command="/home/deploy/civic-backend/deploy/ssh-release.sh" ssh-ed25519 AAAA... github-deploy
```

Its private half, the server address and `ssh-keyscan <server>` go into the `production`
environment of **both** repositories as `DEPLOY_SSH_KEY`, `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS`,
with you as a required reviewer.

## 2. DNS

Point `api`, `admin` and `app` at the server's public IP with A records. In Cloudflare keep them
**DNS only** (grey cloud): Caddy gets its certificates directly, and the API sees real client
addresses for its rate limits.

## 3. Settings

As `deploy`:

```bash
git clone https://github.com/manthan161203/civic-backend.git ~/civic-backend
cd ~/civic-backend
cp deploy/production.env.example .env && chmod 600 .env
nano .env                       # fill in every <...>; secrets from `openssl rand -hex 32`
mkdir -p credentials && chmod 700 credentials
# From your laptop: scp credentials/firebase-adminsdk.json deploy@<server>:civic-backend/credentials/
```

## 4. First release

Tag `v1.0.0` on `production` in both repositories and let both Release workflows push their images
(approve or reject their deploy jobs; the first release is done by hand). Then:

```bash
cd ~/civic-backend
git fetch --tags && git checkout --detach v1.0.0
deploy/release.sh all v1.0.0
deploy/compose.sh run --rm api python scripts/seed_locations.py   # districts, talukas, wards; safe to re-run
deploy/compose.sh ps                                             # all running, api healthy
curl -fsS https://api.<domain>/health/ready
deploy/compose.sh logs api | grep "Configuration validated"     # environment=production
```

If the API exits at once, `deploy/compose.sh logs api` lists every unsafe setting together; fix
them in `.env` and run `deploy/compose.sh up -d` again. Never loosen `validate_settings` to make
it start.

GHCR packages pushed from a public repository are public. If a pull is refused, open the package on
GitHub (Packages → the image → Package settings) and set its visibility to public.

## 5. The first admin

`POST /api/v1/setup/admin` needs `SETUP_TOKEN` while no admin exists:

```bash
curl -fsS -X POST https://api.<domain>/api/v1/setup/admin \
  -H 'Content-Type: application/json' -H "X-Setup-Token: <SETUP_TOKEN>" \
  -d '{"phone": "+91XXXXXXXXXX", "name": "State Admin"}'
```

Sign-in codes go by email until SMS is set up, and the setup call records no email. Add yours to
the account once. Signing in with the emailed code then proves the address:

```bash
deploy/compose.sh exec db psql -U civic -d civic -c \
  "UPDATE users SET email = '<you@example.com>' WHERE phone = '+91XXXXXXXXXX' AND role = 'admin';"
```

Then open `https://admin.<domain>`, sign in with the phone number, and enter the code from your
email. That sign-in marks the address verified, so "Sign in with Google" with the same address
works from then on as well.

## 6. Backups

```bash
crontab -e
30 2 * * * /home/deploy/civic-backend/deploy/nightly-backup.sh >> /home/deploy/civic-backup.log 2>&1
```

Each night this writes a verified dump and a photo archive into the `backups` volume (14 days are
kept), then copies them to the bucket in `OFFSITE_S3_*` and removes copies there older than
`OFFSITE_RETENTION_DAYS`. Run it once by hand after the install, check the bucket, then practise a
restore into a scratch database as [RESTORE.md](../RESTORE.md) describes. Every backend release
also takes a backup before it migrates.

## 7. Rollback

- **Automatic:** an unhealthy release puts the previous versions back by itself.
- **By hand, through GitHub:** run the Release workflow (Actions → Release → Run workflow) with the
  earlier tag. Approve it as usual.
- **By hand, on the server:** `deploy/release.sh backend v1.1.0` (or `frontend`). For the backend,
  first `git checkout --detach v1.1.0` so the compose files match.
- **A migration that broke the previous code:** restore the backup taken before it (RESTORE.md),
  then release the previous tag.

`deploy/.versions.env` holds the versions running now; `deploy/.versions.last-good.env` the last
release that passed its health check.

## 8. Logs and checks

```bash
deploy/compose.sh logs -f --tail 200 api     # also jobs, admin, web, caddy, db
deploy/compose.sh ps                         # state and health of each container
df -h && docker system df                    # disk; releases prune images older than a week
```

Errors go to Sentry. An uptime monitor (UptimeRobot, free) on `https://api.<domain>/health/ready`
and `https://app.<domain>` emails you when either stops answering.

## 9. Account deletion requests

People who cannot delete their account in the app (field workers have no delete button; others
lose access to their phone) ask by email, as the website's `/delete-account` page explains. First
check the request comes from the owner: it was sent from the email on the account, or the person
can read back a code sent to the account's phone. Then run the same deletion as `DELETE /api/v1/me`:

```bash
deploy/compose.sh run --rm api python scripts/delete_account.py --phone 9876543210         # check only
deploy/compose.sh run --rm api python scripts/delete_account.py --phone 9876543210 --yes   # delete
deploy/compose.sh run --rm api python scripts/delete_account.py --email someone@example.com --yes
```

Reply to confirm. The admin console's "delete user" only deactivates an account; it does not
erase the person's details, so it is not the tool for these requests.

## 10. Refreshing districts, talukas and wards

`scripts/locations_gujarat.csv` comes from the Government of India's Local Government Directory
(lgdirectory.gov.in). To refresh it, download two reports from Download Directory → "one entity
at a time", state Gujarat, XLS (each asks for a CAPTCHA): "All Sub-Districts of a State",
"Wards of Urban local bodies along with coverage details" and "PRI Local Body of a State" (gram
panchayats, which become the wards of rural talukas). Then, on a development machine:

```bash
uv run python scripts/build_lgd_locations.py --subdistricts <sub-districts.xlsx> \
    --wards <wards.xlsx> --panchayats <pri.xlsx> --out scripts/locations_gujarat.csv \
    --cache /tmp/lgd-geocode.json
```

LGD does not say which taluka a ward is in. The script places a town's wards in the taluka named
after it, and wards of a city split into several talukas (Ahmedabad, Surat, Vadodara, Rajkot,
Bhavnagar) in the nearest taluka by map position, so a ward near a taluka border can be filed in
the neighbouring one. The app cannot move a ward to another taluka, so fix such a ward in the
CSV (or by SQL) rather than in the admin console. Commit the new CSV, release, then run the seed command
from section 4: it only adds what is missing and never renames or deletes. Gram panchayats sit at
their taluka's centre, numbered after the town's wards; a taluka with neither gets one
"<Taluka> (whole taluka)" ward so citizens there can finish setup.

## Limits to keep in mind

- Brevo's free plan sends 300 emails a day; sign-in codes count against it.
- Geocoding uses the free OpenStreetMap service: one lookup a second, cached for 30 days.
- No SMS until DLT registration and MSG91 (`~/civic-tasks-for-me/01`, step 5): codes go by email,
  issue status texts are not sent, and phone-number changes are refused.
- Aadhaar sign-in is off (`AADHAAR_ENABLED=false`).
- One server: a hardware failure means restoring from the off-server backup onto a new one.
