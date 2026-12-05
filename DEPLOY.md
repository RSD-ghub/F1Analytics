# Deploying

One small VM running `docker-compose.prod.yml`. Caddy terminates TLS and is the
only thing listening on the public interface; everything else — including the
database — lives on the internal compose network.

**The compose path was first run on 28 Nov 2026**, in a cloud test machine
with `DOMAIN=localhost`: all eight containers built and came up healthy, the
site and `/api/health` answered through Caddy, `/api/docs` was 404, and Mongo
and the service ports were not reachable from the host. Not yet tested: a real
Let's Encrypt certificate (needs a real domain), ingestion from FastF1 inside a
container, and a 4 GB machine under load. Read the logs on the first real
start rather than assuming a healthy `docker ps` means the thing works.

---

## 1. The box

A 2 vCPU / 4 GB instance is comfortable; 2 GB is tight once FastF1 is parsing a
session. Debian or Ubuntu.

On Ubuntu (including Oracle Cloud's Always Free ARM servers), one script does
this section, the firewall, the clone and `.env`, then runs the preflight and
starts the stack. Run it as the normal login user, not root:

```bash
scp scripts/server_setup.sh ubuntu@<server-ip>:      # from the Mac
ssh -t ubuntu@<server-ip> bash server_setup.sh       # run again after each step it asks for
```

By hand instead:

```bash
# On the VM, as root. On Ubuntu the compose plugin package is docker-compose-v2;
# docker-compose-plugin exists only in Docker's own apt repository.
apt update && apt install -y docker.io docker-compose-v2 git
systemctl enable --now docker
```

**Oracle Cloud** blocks ports twice: in the subnet's security list (add ingress
rules for TCP 80 and 443 from 0.0.0.0/0) and in the image's own iptables,
which rejects everything but ssh. `server_setup.sh` opens the second; ufw is
not used there because it fights Oracle's rules.

Point an A record at the box **before** starting Caddy. Let's Encrypt validates
by connecting back to the name, so a certificate cannot be issued for a host
that does not yet resolve.

### Firewall

Compose publishes only 80 and 443, but a firewall is the thing that stays
correct when a later edit to a compose file is not.

```bash
ufw default deny incoming
ufw allow OpenSSH
ufw allow 80,443/tcp
ufw enable
```

Docker manipulates iptables directly and can bypass ufw for published ports.
That is precisely why `docker-compose.prod.yml` publishes nothing except Caddy —
the firewall is the second line, not the first.

---

## 2. Configuration

```bash
git clone <repo> f1 && cd f1
cp .env.example .env
```

Fill in `.env`:

```bash
python3 -c "import secrets; print('JWT_SECRET=' + secrets.token_urlsafe(48))"
python3 -c "import secrets; print('MONGO_PASSWORD=' + secrets.token_urlsafe(32))"
```

`DOMAIN` and `ACME_EMAIL` are required. `TINKER_API_KEY` is optional — without
it Bernie degrades cleanly and the rest of the product is unaffected.

Do not carry `ANTHROPIC_API_KEY` over. Nothing reads it any more.

### Rotating secrets

Every secret on the server is new and is made on the server. None is copied
from the Mac's `.env`, and none is pasted into a chat, a ticket or a terminal
session someone else can read:

| Secret | What to do |
|---|---|
| `JWT_SECRET` | New, made on the box (above). Different from the Mac's, so a token from one never works on the other. |
| `MONGO_PASSWORD` | New, made on the box (above). Set before the first start: Mongo creates the root user from it once and ignores a later change. |
| `TINKER_API_KEY` | A separate key for the server, so it can be revoked without breaking the Mac. |
| `ANTHROPIC_API_KEY` | Revoke the old key in its console, even though nothing reads it. |
| `SMTP_PASSWORD` | An app password made for this server only. |
| F1TV | Never in `.env`. After the first start, sign in on the site as an `ADMIN_EMAILS` account and use Connect F1TV on the Data health page. The token lives in the `f1tv_token` volume, so a redeploy keeps it. It still expires every ~4 days. |

To rotate `JWT_SECRET` later, change it and restart core-api. Every session
is signed out. That is the point.

---

## 3. Start

The Python services run as user id 10001, not root. `fastf1-data/` is mounted
from the host, so give that user write access before the first start:

```bash
mkdir -p fastf1-data && sudo chown -R 10001:10001 fastf1-data
```

The live-feed recordings and the F1TV token are on named volumes
(`live_recordings`, `f1tv_token`), which take their owner from the image, so
they need nothing here.

Then check everything above in one go. It changes nothing and exits non-zero
while something is still missing: the `.env` values, folder ownership, DNS
pointing at this box, the compose file parsing, and ports 80/443 being free.

```bash
scripts/deploy_preflight.sh
```

```bash
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs -f caddy
```

Caddy's first run obtains the certificate. If it loops, the cause is almost
always DNS not yet resolving to this host.

### Verify nothing but Caddy is reachable

Do this from somewhere else, not from the VM.

```bash
curl -I https://$DOMAIN/                       # 200
curl -sS https://$DOMAIN/api/health            # {"status":"ok",...}
nc -z -w3 $DOMAIN 27017 && echo "DATABASE IS EXPOSED — STOP" || echo "database not reachable (correct)"
nc -z -w3 $DOMAIN 8000  && echo "core-api directly exposed — STOP" || echo "core-api internal (correct)"
curl -s -o /dev/null -w "%{http_code}\n" https://$DOMAIN/api/docs   # 404: API docs hidden (ENVIRONMENT=production)
curl -sI https://$DOMAIN/ | grep -i cache-control               # no-cache: a redeploy reaches phones at once
```

### Before switching the security policy to enforcing

The Content-Security-Policy in `Caddyfile` ships report-only, so a mistake
in it blocks nothing. Open the site in a desktop browser with the console
open and go through Home (headshots and the globe), a race weekend, the blog,
Track record, Live and Bernie. Look for "Content-Security-Policy" reports. With
none, rename the header to `Content-Security-Policy` in `Caddyfile` and run
`docker compose -f docker-compose.prod.yml restart caddy`. With some, add the
origin each report names and look again.

---

## 4. Load the data

The app starts empty. There are two ways to fill it.

### From the Mac (minutes, recommended)

Copy the Mac's database across once, before anyone else uses the site. Run
this **on the Mac**, from the repo folder, with the server's stack already up:

```bash
brew tap mongodb/brew && brew install mongodb/brew/mongodb-database-tools          # once, for mongodump
scripts/copy_data_to_server.sh root@<server-ip>                    # repo in ~/f1
scripts/copy_data_to_server.sh root@<server-ip> --remote-dir /srv/f1
```

It exports `f1_ingestion`, `f1_prediction`, `f1_core` and `f1_scoring`,
uploads them over ssh and restores them into the server's Mongo, then restarts
the services. The database password is read from the server's `.env` on the
server. Accounts come across too, so you sign in with your Mac login (every
session is new, because `JWT_SECRET` differs).

It refuses to run against a server database that already has data, so a second
run cannot overwrite forecasts the server has locked since. `--replace`
overwrites; use it only before testers start. From then on the server fetches
new sessions itself and the two copies drift apart, which is fine: the Mac is
the backup, the server is what testers see.

Model files are not copied, because they ship in the image from git. The
script warns if the Mac has refitted ones that are not committed.

Tested 28 Nov 2026 against this compose file (fresh stack, real mongodump and
mongorestore, Mongo 7.0). FastF1's file cache (`fastf1-data/`) is not copied;
the server rebuilds it as it needs sessions.

### From scratch (hours)

Ingestion runs through the service's own pipeline so it inherits the
completeness guarantee.

```bash
C="docker compose -f docker-compose.prod.yml exec ingestion-service"

# Classifications and qualifying. Hours for the full range — run it in tmux.
$C python scripts/backfill.py results 2010 2026

# Practice long-run pace (2018+).
$C python scripts/backfill.py practice 2018 2026

# The forward calendar, without which no lock window can fire.
$C curl -X POST "http://localhost:8001/forward/refresh-calendar?from_season=2026&to_season=2027"
```

Then train, or copy `app/model_weights.json` from a machine that already has it:

```bash
docker compose -f docker-compose.prod.yml exec prediction-service \
  python scripts/train_model.py --from-api --from-season 2010 \
  --validation-seasons 2022,2023 --write
```

prediction-service refuses to serve forecasts without weights, so this is not
optional.

### Where the model lives

The artifact ships inside the image, but it is not *kept* there. On first boot
the packaged copy is seeded into the `model_data` volume mounted at
`/data/model`, and from then on the volume is authoritative — the image copy is
ignored.

That split exists because a promotion writes three things: the new weights, the
archived predecessor, and the decision history. Written into the image's own
filesystem they would survive exactly until the next `up --build`, which
restores the layer and puts the old champion back. Nothing would fail. The
retraining loop would report a promotion, serve the new model, and quietly undo
itself on the next deploy — taking the archive that keeps published forecasts
reproducible with it.

```bash
docker compose -f docker-compose.prod.yml exec prediction-service \
  ls -la /data/model          # weights, model_archive/, promotion_history.json
```

To retrain through the gate on the box, export the corpus and run it — the
script is in the image:

```bash
P="docker compose -f docker-compose.prod.yml exec prediction-service"

$P python -c "import asyncio,json; \
from app.services.ingestion_client import IngestionClient; \
from app.training import corpus; \
r,_=asyncio.run(corpus.load(IngestionClient('http://ingestion-service:8001'),2010,2026,require_complete=False)); \
open('/data/model/results.jsonl','w').writelines(json.dumps(x.model_dump(mode='json'))+chr(10) for x in r)"

$P python scripts/retrain.py /data/model/results.jsonl           # reports only
$P python scripts/retrain.py /data/model/results.jsonl --apply   # promotes
```

A promotion restarts nothing by itself: the service loads its weights once, at
startup, so the new model is not served until the container is recreated.

```bash
docker compose -f docker-compose.prod.yml restart prediction-service
```

Back the volume up alongside the predictions (§7). The weights can be retrained
from the corpus, but the archive cannot be reconstructed — it is the only record
of which weights produced which published forecast.

---

## 5. What runs by itself

| Job | Where | Cadence |
|---|---|---|
| Gap healing for the current season | ingestion | `AUTO_REFRESH_HOURS`, default 24 |
| Look for a published FIA starting grid | ingestion | `GRID_CHECK_MINUTES`, default 30 |
| Fire lock windows | prediction | `LOCK_CHECK_MINUTES`, default 5 |

All three tick once at startup as well as on their interval, so a restart does
not postpone an open window.

Retraining is scheduled from outside the services, with
`scripts/weekly_retrain.sh`. It exports results from ingestion, runs
`retrain.py` behind the promotion gate, refits the pace network and finishes
with the smoke test. It is report-only unless given `--apply`, and exits
non-zero if any step fails. A crontab line is in the script's header; restart
prediction-service after an `--apply` run that promoted.

Every request now carries an `X-Request-ID` (minted, or kept from the caller),
which is echoed on the response, put on each log line and forwarded by core-api
to the services it calls. Set `LOG_FORMAT=json` for one JSON object per line.
`/data-health` (page and API) shows completeness, open gaps and row counts.

Reconciliation after a race is still manual:

```bash
docker compose -f docker-compose.prod.yml exec scoring-service \
  curl -X POST http://localhost:8003/reconcile/2026/14
```

---

## 6. Costs that can run away

**Bernie spends real money per call.** Conversations require an account and are
capped per user per day, with a global daily ceiling behind that — per-user
limits multiply by however many accounts someone registers. Explanations
(`/bernie/why`) are cached against the prediction, so they cost one call per
forecast rather than one per reader.

Set both in `.env`. `0` disables a limit, which is fine locally and reckless in
public.

**Race replays and simulations are throttled.** They need no sign-in, and a
new one keeps prediction-service busy for tens of seconds, in the process
that also locks forecasts. core-api allows `HEAVY_REQUESTS_PER_WINDOW` (default
30) per address every 10 minutes and answers 429 after that. Reading the site
normally uses a handful.

**Registration is open but throttled.** Login, register and password reset are
rate limited per address in memory (`services/rate_limit.py`), which resets on a
restart and is per process. There is still no email verification. For a small
public deployment this is usually survivable; if the app gets attention, email
verification is the next thing to add.

---

## 7. Backups

The corpus is re-ingestable from FastF1 and the model can be retrained. What is
**not** recoverable is `f1_prediction.predictions` — locked forecasts are the
product's entire claim, and a lost prediction cannot be honestly recreated
because any replacement would be written after the race.

`scripts/backup_mongo.sh` dumps `f1_prediction`, `f1_core` (accounts and
Bernie conversations) and `f1_scoring` into a dated folder and keeps the newest
30. It uses `mongodump` when installed, otherwise the `f1_mongodb` container
with `MONGO_USER` / `MONGO_PASSWORD` from the environment:

```bash
set -a; . ./.env; set +a
BACKUP_DIR=/srv/f1-backups scripts/backup_mongo.sh
```

Run it nightly and keep the copies off the box, for example with cron:

```
30 3 * * * cd /srv/f1 && set -a && . ./.env && set +a && BACKUP_DIR=/srv/f1-backups scripts/backup_mongo.sh >> /var/log/f1-backup.log 2>&1
```

Restore one database with
`mongorestore --gzip --archive=<folder>/f1_prediction.archive.gz`.

## 8. Alerts

scoring-service checks every hour for a lock window that passed with no
forecast, or a race still unscored 30 hours after the start, and sends each
problem once to `ALERT_WEBHOOK_URL` (see `.env.example`; an ntfy.sh topic gives
a phone push with no account). `GET /watchdog` on scoring-service lists what it
would alert about now; `POST /watchdog/test` sends a test alert.
