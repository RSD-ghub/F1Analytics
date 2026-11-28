#!/usr/bin/env bash
# One-command setup of a fresh Ubuntu server (22.04 or 24.04, x86 or ARM, for
# example an Oracle Cloud Always Free instance) to run the production stack.
#
# Run it ON THE SERVER, as the normal login user (ubuntu on Oracle), with sudo
# available. It is safe to run again: every step checks before it changes.
#
#   bash server_setup.sh          # after copying it up with scp
#
# Steps:
#   1. Install Docker and the compose plugin; let this user run docker.
#   2. Open ports 80 and 443 in the server's own firewall. Oracle's Ubuntu
#      images ship iptables rules that reject everything except ssh, on top of
#      the cloud's security list; both have to allow the ports.
#   3. Make a read-only deploy key and clone the repository into ~/f1. The
#      first run stops here and prints the key to add on GitHub.
#   4. Write ~/f1/.env with secrets made on this box (never copied from the
#      Mac), asking for the domain and email addresses.
#   5. Run scripts/deploy_preflight.sh, then build and start the stack.
#
# Then copy the data from the Mac with scripts/copy_data_to_server.sh.
#
# Settings (environment): REPO (default git@github.com:RSD-ghub/F1Analytics.git),
# BRANCH (default main), APP_DIR (default ~/f1).
set -euo pipefail

REPO="${REPO:-git@github.com:RSD-ghub/F1Analytics.git}"
BRANCH="${BRANCH:-main}"
APP_DIR="${APP_DIR:-$HOME/f1}"
KEY="$HOME/.ssh/f1_deploy"

say() { printf '\n== %s\n' "$*"; }

if [[ "$(id -u)" == 0 ]]; then
  echo "error: run this as your normal login user (e.g. ubuntu), not root; it uses sudo where needed." >&2
  exit 1
fi

# ── 1. Docker ────────────────────────────────────────────────────────────────
say "1/5 Docker"
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  sudo apt-get update -q
  # Ubuntu's own packages: docker-compose-v2 is the `docker compose` plugin.
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
    docker.io docker-compose-v2 git iptables-persistent dnsutils curl
  sudo systemctl enable --now docker
fi
if ! id -nG | tr ' ' '\n' | grep -qx docker; then
  sudo usermod -aG docker "$USER"
  echo "Added $USER to the docker group. Log out, log back in, and run this script again."
  exit 0
fi
docker compose version

# ── 2. Server firewall ───────────────────────────────────────────────────────
say "2/5 Ports 80 and 443"
for port in 80 443; do
  if sudo iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
    echo "port $port already open"
  else
    # Insert before Oracle's catch-all REJECT, or at the top when there is none.
    reject="$(sudo iptables -L INPUT --line-numbers -n | awk '$2=="REJECT"{print $1; exit}')"
    sudo iptables -I INPUT "${reject:-1}" -p tcp --dport "$port" -m state --state NEW -j ACCEPT
    echo "opened port $port"
  fi
done
sudo netfilter-persistent save >/dev/null 2>&1 || true
echo "Also allow 80 and 443 in the cloud's own firewall (Oracle: the subnet's security list)."

# ── 3. Code ──────────────────────────────────────────────────────────────────
say "3/5 Code"
if [[ ! -d "$APP_DIR/.git" ]]; then
  if [[ ! -f "$KEY" ]]; then
    mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
    ssh-keygen -q -t ed25519 -N "" -C "f1-server-deploy" -f "$KEY"
  fi
  export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
  if ! git clone -q --branch "$BRANCH" "$REPO" "$APP_DIR" 2>/dev/null; then
    echo
    echo "GitHub does not know this server yet. Add this key as a read-only deploy key:"
    echo "  GitHub > the repository > Settings > Deploy keys > Add deploy key"
    echo "  (leave 'Allow write access' unticked)"
    echo
    cat "$KEY.pub"
    echo
    echo "Then run this script again."
    exit 0
  fi
  git -C "$APP_DIR" config core.sshCommand "ssh -i $KEY -o IdentitiesOnly=yes"
fi
cd "$APP_DIR"
git log --oneline -1

# ── 4. .env ──────────────────────────────────────────────────────────────────
say "4/5 Settings"
set_env() {  # replace KEY=... in .env, or add it
  python3 - "$1" "$2" <<'PY'
import re, sys
k, v = sys.argv[1], sys.argv[2]
s = open(".env").read()
line = f'{k}="{v}"'
if re.search(rf'(?m)^{k}=', s):
    s = re.sub(rf'(?m)^{k}=.*$', lambda _: line, s)
else:
    s = s.rstrip("\n") + "\n" + line + "\n"
open(".env", "w").write(s)
PY
}
if [[ ! -f .env ]]; then
  secret() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }
  read -r -p "Site address (e.g. f1deepu.duckdns.org): " domain
  read -r -p "Your email (for the certificate, and the admin who connects F1TV): " email
  testers=""
  while [[ -z "$testers" ]]; do
    read -r -p "Testers' emails allowed to sign up, comma separated: " testers
  done
  read -r -p "ntfy topic URL for alerts (Enter to skip): " alert
  cp .env.example .env
  set_env DOMAIN "$domain"
  set_env ACME_EMAIL "$email"
  set_env ADMIN_EMAILS "$email"
  set_env SIGNUP_EMAILS "$testers"
  set_env PUBLIC_BASE_URL "https://$domain"
  set_env ALERT_WEBHOOK_URL "$alert"
  set_env JWT_SECRET "$(secret 48)"
  set_env MONGO_PASSWORD "$(secret 32)"
  chmod 600 .env
  echo "Wrote $APP_DIR/.env. Add TINKER_API_KEY there for Bernie (a new key for this server)."
else
  echo ".env already exists; leaving it alone"
fi

mkdir -p fastf1-data
[[ "$(stat -c %u fastf1-data)" == 10001 ]] || sudo chown -R 10001:10001 fastf1-data

# ── 5. Start ─────────────────────────────────────────────────────────────────
say "5/5 Check and start"
if ! scripts/deploy_preflight.sh; then
  echo
  echo "Fix the FAIL lines above (often: the domain does not point at this server yet), then run again."
  exit 1
fi
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
echo
echo "Started. Next, on the Mac: scripts/copy_data_to_server.sh $USER@<this server's IP>"
