"""scripts/copy_data_to_server.sh: exports, uploads, restores, and will not
overwrite a server that already has data unless told to.

mongodump, ssh, scp and docker are replaced by small fakes on PATH. The fake
ssh runs the remote half locally with bash, the way real ssh hands it to the
server's shell, so the quoting of the arguments is exercised too.
"""

import os
import stat
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "copy_data_to_server.sh"

FAKES = {
    "mongodump": """#!/usr/bin/env bash
for a in "$@"; do case "$a" in --archive=*) echo dump > "${a#--archive=}";; esac; done
""",
    # ssh <target> <words...>: the words are joined and run by the remote shell.
    "ssh": """#!/usr/bin/env bash
shift
exec bash -c "$*"
""",
    "scp": """#!/usr/bin/env bash
args=(); for a in "$@"; do [[ "$a" == -q ]] || args+=("${a#*:}"); done
cp "${args[@]}"
""",
    "docker": """#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
case "$1" in
  ps) echo f1_mongodb ;;
  exec)
    if [[ " $* " == *" mongosh "* ]]; then echo "${FAKE_COUNT:-0}"; fi
    if [[ " $* " == *" mongorestore "* ]]; then cat > /dev/null; fi ;;
esac
""",
}


def _setup(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in FAKES.items():
        p = bin_dir / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    remote = tmp_path / "server f1"
    remote.mkdir()
    (remote / ".env").write_text('MONGO_USER="f1"\nMONGO_PASSWORD="secret-on-server"\n')
    log = tmp_path / "docker.log"
    log.touch()
    return bin_dir, remote, log


def _run(tmp_path, *args, count="0"):
    bin_dir, remote, log = _setup(tmp_path)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
               FAKE_LOG=str(log), FAKE_COUNT=count, TMPDIR=str(tmp_path))
    out = subprocess.run(["bash", str(SCRIPT), "root@server", "--remote-dir", str(remote), *args],
                         capture_output=True, text=True, env=env)
    return out, log.read_text()


def test_copies_every_database_to_an_empty_server(tmp_path):
    out, log = _run(tmp_path)
    assert out.returncode == 0, out.stderr
    for db in ("f1_ingestion", "f1_prediction", "f1_core", "f1_scoring"):
        assert f"--nsInclude {db}.*" in log
    # The password came from the server's .env, not from this side.
    assert "-p secret-on-server" in log
    assert "compose -f docker-compose.prod.yml restart" in log
    # Stale answers from the empty database must not outlive the copy.
    assert "exec f1_redis redis-cli FLUSHALL" in log


def test_refuses_a_server_that_already_has_data(tmp_path):
    out, log = _run(tmp_path, count="1200")
    assert out.returncode == 3
    assert "already hold data" in out.stderr
    assert "mongorestore" not in log


def test_replace_overwrites_a_server_with_data(tmp_path):
    out, log = _run(tmp_path, "--replace", count="1200")
    assert out.returncode == 0, out.stderr
    assert log.count("mongorestore") == 4


def test_needs_a_server(tmp_path):
    out = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True)
    assert out.returncode == 2
    assert "give the server" in out.stderr
