#!/usr/bin/env bash
# Checks to run ON THE VM, from the repo folder, before the first
#   docker compose -f docker-compose.prod.yml up -d --build
#
# It changes nothing: it reads .env, asks DNS and Docker some questions, and
# prints what is wrong. Exit 0 = ready, 1 = something must be fixed first.
# Warnings (WARN) do not fail it; they are things a public site should have.
#
#   scripts/deploy_preflight.sh             # all checks
#   scripts/deploy_preflight.sh --offline   # skip DNS and the public IP lookup
#
# For the tests: PREFLIGHT_ENV_FILE, PREFLIGHT_DATA_DIR and PREFLIGHT_UID point
# it elsewhere, and PREFLIGHT_SKIP_DOCKER=1 skips the compose and port checks.

set -u
cd "$(dirname "$0")/.." || exit 1

OFFLINE=0
[ "${1:-}" = "--offline" ] && OFFLINE=1
ENV_FILE="${PREFLIGHT_ENV_FILE:-.env}"

failures=0
fail() { echo "FAIL  $*"; failures=$((failures + 1)); }
warn() { echo "WARN  $*"; }
ok()   { echo "ok    $*"; }

if [ ! -f "$ENV_FILE" ]; then
  fail "$ENV_FILE is missing: cp .env.example .env and fill it in (DEPLOY.md section 2)"
  exit 1
fi

# Read a value without sourcing the file, so nothing in it runs.
value() {
  grep -E "^[[:space:]]*$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- \
    | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}

DOMAIN="$(value DOMAIN)"
ACME_EMAIL="$(value ACME_EMAIL)"
JWT_SECRET="$(value JWT_SECRET)"
MONGO_USER="$(value MONGO_USER)"
MONGO_PASSWORD="$(value MONGO_PASSWORD)"

# ── Required values ──────────────────────────────────────────────────────────
if [ -z "$DOMAIN" ] || [ "$DOMAIN" = "f1.example.com" ]; then
  fail "DOMAIN is not set to the site's real hostname"
else
  ok "DOMAIN=$DOMAIN"
fi
if [ -z "$ACME_EMAIL" ] || [ "$ACME_EMAIL" = "you@example.com" ]; then
  fail "ACME_EMAIL is not set (Let's Encrypt sends expiry notices there)"
else
  ok "ACME_EMAIL set"
fi
if [ "${#JWT_SECRET}" -lt 32 ]; then
  fail "JWT_SECRET is missing or shorter than 32 characters; make a new one ON THIS BOX:
        python3 -c \"import secrets; print(secrets.token_urlsafe(48))\""
else
  ok "JWT_SECRET is ${#JWT_SECRET} characters"
fi
[ -n "$MONGO_USER" ] && ok "MONGO_USER set" || fail "MONGO_USER is not set"
if [ "${#MONGO_PASSWORD}" -lt 16 ]; then
  fail "MONGO_PASSWORD is missing or shorter than 16 characters; make a new one ON THIS BOX:
        python3 -c \"import secrets; print(secrets.token_urlsafe(32))\""
else
  ok "MONGO_PASSWORD is ${#MONGO_PASSWORD} characters"
fi

# ── Rotation: nothing carried over from the Mac or a transcript ──────────────
if [ -n "$(value ANTHROPIC_API_KEY)" ]; then
  fail "ANTHROPIC_API_KEY is set; nothing reads it. Remove it, and revoke that key"
fi
if [ -n "${MAC_JWT_SECRET:-}" ] && [ "$MAC_JWT_SECRET" = "$JWT_SECRET" ]; then
  fail "JWT_SECRET is the same as the Mac's; the server needs its own"
fi

# ── Should have ──────────────────────────────────────────────────────────────
[ -n "$(value SIGNUP_EMAILS)" ] || fail "SIGNUP_EMAILS is empty: anyone with the link could create an account; list the testers' emails"
[ -n "$(value ADMIN_EMAILS)" ] || warn "ADMIN_EMAILS is empty: nobody can connect F1TV on the Data health page"
[ -n "$(value ALERT_WEBHOOK_URL)" ] || warn "ALERT_WEBHOOK_URL is empty: no watchdog or race-weekend pushes"
[ -n "$(value SMTP_HOST)" ] || warn "SMTP_HOST is empty: password-reset links are only written to the log"
[ -n "$(value PUBLIC_BASE_URL)" ] || warn "PUBLIC_BASE_URL is empty: reset links cannot name the site"
[ -n "$(value TINKER_API_KEY)" ] || warn "TINKER_API_KEY is empty: Bernie will say she is unavailable"

# ── The FastF1 folder belongs to the services' user (uid 10001) ──────────────
DATA_DIR="${PREFLIGHT_DATA_DIR:-fastf1-data}"
SERVICE_UID="${PREFLIGHT_UID:-10001}"
if [ -d "$DATA_DIR" ]; then
  owner="$(stat -c %u "$DATA_DIR" 2>/dev/null || stat -f %u "$DATA_DIR")"
  if [ "$owner" = "$SERVICE_UID" ]; then
    ok "$DATA_DIR owned by $SERVICE_UID"
  else
    fail "$DATA_DIR is owned by uid $owner; run: sudo chown -R 10001:10001 fastf1-data"
  fi
else
  fail "$DATA_DIR/ does not exist; run: mkdir -p fastf1-data && sudo chown -R 10001:10001 fastf1-data"
fi

# ── DNS must point here before Caddy's first start ───────────────────────────
if [ "$OFFLINE" = 0 ] && [ -n "$DOMAIN" ]; then
  resolved="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk 'NR==1{print $1}')"
  public="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)"
  if [ -z "$resolved" ]; then
    fail "$DOMAIN does not resolve yet; add the A record and wait before starting Caddy"
  elif [ -n "$public" ] && [ "$resolved" != "$public" ]; then
    fail "$DOMAIN resolves to $resolved but this box is $public"
  else
    ok "$DOMAIN resolves to ${resolved}${public:+ (this box)}"
  fi
fi

# ── Docker: the compose file parses, and 80/443 are free ─────────────────────
if [ "${PREFLIGHT_SKIP_DOCKER:-0}" != 1 ]; then
  errors="$(mktemp)"
  if docker compose --env-file "$ENV_FILE" -f docker-compose.prod.yml config -q 2>"$errors"; then
    ok "docker-compose.prod.yml parses"
  else
    fail "docker compose config failed: $(head -3 "$errors")"
  fi
  rm -f "$errors"
  for port in 80 443; do
    if ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; then
      if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx f1_caddy; then
        ok "port $port held by f1_caddy (already running)"
      else
        fail "port $port is already in use by something else"
      fi
    else
      ok "port $port free"
    fi
  done
fi

echo
if [ "$failures" -gt 0 ]; then
  echo "$failures thing(s) to fix before the first start."
  exit 1
fi
echo "Ready: docker compose -f docker-compose.prod.yml up -d --build"
