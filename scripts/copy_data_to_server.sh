#!/usr/bin/env bash
# Copy the Mac's database to the server, once, so the hosted site starts with
# every lap, forecast, account and score the Mac already has. Re-ingesting all
# of it from FastF1 on the server would take hours; this takes minutes.
#
# Run it ON THE MAC, from the repo folder, after the server's stack is up
# (DEPLOY.md section 3) and before anyone else uses the site:
#
#   scripts/copy_data_to_server.sh root@203.0.113.10
#   scripts/copy_data_to_server.sh root@203.0.113.10 --remote-dir /srv/f1
#   scripts/copy_data_to_server.sh root@203.0.113.10 --replace   # overwrite
#
# What it does:
#   1. mongodump each database on the Mac into a temporary folder.
#   2. Upload the dumps over ssh (scp).
#   3. On the server, mongorestore them into the f1_mongodb container. The
#      database password is read from the server's own .env, on the server,
#      so it never passes through the Mac or this terminal.
#
# Safety: by default it refuses to touch a server database that already has
# data, so a second run cannot overwrite forecasts the server has locked since.
# --replace drops and replaces those databases; use it only before testers
# start, or when you mean to throw the server's copy away.
#
# The model files are not copied: they ship in the image from git. If the Mac
# has refitted ones that are not committed, this says so and you should commit
# and push them before building on the server.
#
# Settings (environment):
#   MONGO_URI   the Mac's database, default mongodb://localhost:27017
#   DATABASES   default "f1_ingestion f1_prediction f1_core f1_scoring"
#   SSH / SCP   the commands to use, default ssh / scp (the tests replace them)
#
# Needs on the Mac: mongodump (brew tap mongodb/brew && brew install mongodb/brew/mongodb-database-tools), ssh, scp.
set -euo pipefail

usage() {
  sed -n '2,/^set -euo/p' "$0" | sed -e '$d' -e 's/^# \{0,1\}//'
  exit "${1:-0}"
}

target=""
remote_dir="f1"
replace=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage 0 ;;
    --remote-dir) remote_dir="${2:?--remote-dir needs a folder}"; shift 2 ;;
    --replace) replace=1; shift ;;
    -*) echo "error: unknown option $1" >&2; usage 2 ;;
    *)
      if [[ -n "$target" ]]; then echo "error: one server only" >&2; usage 2; fi
      target="$1"; shift ;;
  esac
done
[[ -n "$target" ]] || { echo "error: give the server, e.g. root@203.0.113.10" >&2; usage 2; }

MONGO_URI="${MONGO_URI:-mongodb://localhost:27017}"
DATABASES="${DATABASES:-f1_ingestion f1_prediction f1_core f1_scoring}"
SSH="${SSH:-ssh}"
SCP="${SCP:-scp}"

cd "$(dirname "$0")/.."

command -v mongodump >/dev/null 2>&1 || {
  echo "error: mongodump is not installed. On a Mac: brew tap mongodb/brew && brew install mongodb/brew/mongodb-database-tools" >&2
  exit 1
}

# Refitted model files the server would not get.
if command -v git >/dev/null 2>&1 && git rev-parse --git-dir >/dev/null 2>&1; then
  changed="$(git status --porcelain -- services/prediction-service/app/'*.json' \
             services/prediction-service/app/model_archive 2>/dev/null || true)"
  if [[ -n "$changed" ]]; then
    echo "WARN  model files on this Mac differ from git, and the server builds from git:"
    echo "$changed" | sed 's/^/        /'
    echo "      Commit and push them, then pull and rebuild on the server, or the"
    echo "      server will forecast with the committed model."
  fi
fi

work="$(mktemp -d "${TMPDIR:-/tmp}/f1-copy.XXXXXX")"
trap 'rm -rf "$work"' EXIT

echo "1/3  exporting from $MONGO_URI"
for db in $DATABASES; do
  out="$work/$db.archive.gz"
  mongodump --quiet --uri "$MONGO_URI" --db "$db" --gzip --archive="$out"
  [[ -s "$out" ]] || { echo "error: export of $db is empty" >&2; exit 1; }
  echo "     $db  $(du -h "$out" | cut -f1)"
done

remote_tmp="/tmp/f1-copy-$(date -u +%Y%m%dT%H%M%SZ)"
echo "2/3  uploading to $target:$remote_tmp"
"$SSH" "$target" "mkdir -p $(printf %q "$remote_tmp")"
"$SCP" -q "$work"/*.archive.gz "$target:$remote_tmp/"

echo "3/3  restoring on the server"
# The remote half reads nothing from this machine except the folder names and
# the --replace flag. It runs under bash on the server. ssh joins its words and
# hands them to the server's shell, so each argument is quoted for that shell.
remote_args="$(printf '%q ' "$remote_dir" "$remote_tmp" "$replace" "$DATABASES")"
"$SSH" "$target" "bash -s -- $remote_args" <<'REMOTE'
set -euo pipefail
remote_dir="$1"; remote_tmp="$2"; replace="$3"; databases="$4"
container="${MONGO_CONTAINER:-f1_mongodb}"
trap 'rm -rf "$remote_tmp"' EXIT

cd "$remote_dir" 2>/dev/null || { echo "error: no folder $remote_dir on the server (use --remote-dir)" >&2; exit 1; }
[[ -f .env ]] || { echo "error: $remote_dir/.env is missing on the server" >&2; exit 1; }

value() {
  grep -E "^[[:space:]]*$1=" .env | tail -1 | cut -d= -f2- \
    | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
user="$(value MONGO_USER)"; pass="$(value MONGO_PASSWORD)"
[[ -n "$user" && -n "$pass" ]] || { echo "error: MONGO_USER / MONGO_PASSWORD not set in $remote_dir/.env" >&2; exit 1; }

docker ps --format '{{.Names}}' | grep -qx "$container" || {
  echo "error: container $container is not running. Start the stack first:" >&2
  echo "       docker compose -f docker-compose.prod.yml up -d" >&2
  exit 1
}

auth=(-u "$user" -p "$pass" --authenticationDatabase admin)

# Documents already in a database on the server.
count() {
  docker exec "$container" mongosh --quiet "${auth[@]}" --eval "
    const d = db.getSiblingDB('$1'); let n = 0;
    d.getCollectionNames().forEach(c => { n += d.getCollection(c).estimatedDocumentCount(); });
    print(n);" | tail -1
}

if [[ "$replace" != 1 ]]; then
  busy=""
  for db in $databases; do
    n="$(count "$db")"
    [[ "$n" == 0 ]] || busy="$busy $db($n)"
  done
  if [[ -n "$busy" ]]; then
    echo "error: these server databases already hold data:$busy" >&2
    echo "       Nothing was changed. Run again with --replace to overwrite them." >&2
    exit 3
  fi
fi

for db in $databases; do
  docker exec -i "$container" mongorestore --quiet "${auth[@]}" --drop \
    --nsInclude "$db.*" --gzip --archive < "$remote_tmp/$db.archive.gz"
  echo "     $db  $(count "$db") documents"
done

# The Redis cache still holds answers built from the empty database (up to
# 24 hours for some pages). mongorestore bypasses the generation bumps that
# normally retire them, so clear it. It is only a cache; nothing is lost.
docker exec "${REDIS_CONTAINER:-f1_redis}" redis-cli FLUSHALL >/dev/null
echo "     cache cleared"

# Services cache what they read; start them fresh on the copied data.
docker compose -f docker-compose.prod.yml restart \
  ingestion-service prediction-service scoring-service core-api >/dev/null
echo "     services restarted"
REMOTE

echo "done. Open the site, sign in with your Mac account, and check Data health."
