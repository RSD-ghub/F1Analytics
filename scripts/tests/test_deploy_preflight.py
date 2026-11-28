"""scripts/deploy_preflight.sh: refuses a half-filled .env, passes a good one."""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy_preflight.sh"

GOOD = """
DOMAIN="f1.deepu.test"
ACME_EMAIL="ops@deepu.test"
JWT_SECRET="{jwt}"
MONGO_USER="f1"
MONGO_PASSWORD="{mongo}"
ADMIN_EMAILS="owner@deepu.test"
SIGNUP_EMAILS="tester@deepu.test"
ALERT_WEBHOOK_URL="https://ntfy.sh/some-topic"
SMTP_HOST="smtp.deepu.test"
PUBLIC_BASE_URL="https://f1.deepu.test"
TINKER_API_KEY="tk"
""".format(jwt="j" * 64, mongo="m" * 43)


def _run(tmp_path, env_text, extra_env=None):
    env_file = tmp_path / ".env"
    env_file.write_text(env_text)
    data = tmp_path / "fastf1-data"
    data.mkdir(exist_ok=True)
    env = dict(os.environ, PREFLIGHT_ENV_FILE=str(env_file), PREFLIGHT_DATA_DIR=str(data),
               PREFLIGHT_UID=str(os.getuid()), PREFLIGHT_SKIP_DOCKER="1")
    env.update(extra_env or {})
    return subprocess.run(["bash", str(SCRIPT), "--offline"], capture_output=True,
                          text=True, env=env)


def test_a_complete_env_is_ready(tmp_path):
    out = _run(tmp_path, GOOD)
    assert out.returncode == 0, out.stdout
    assert "FAIL" not in out.stdout and "WARN" not in out.stdout
    assert "Ready" in out.stdout


def test_the_example_env_is_not(tmp_path):
    example = (SCRIPT.parents[1] / ".env.example").read_text()
    out = _run(tmp_path, example)
    assert out.returncode == 1
    for name in ("DOMAIN", "ACME_EMAIL", "JWT_SECRET", "MONGO_PASSWORD"):
        assert "FAIL  " + name in out.stdout


def test_a_short_secret_and_a_leftover_key_fail(tmp_path):
    text = GOOD.replace("j" * 64, "short") + 'ANTHROPIC_API_KEY="sk-old"\n'
    out = _run(tmp_path, text)
    assert out.returncode == 1
    assert "FAIL  JWT_SECRET" in out.stdout
    assert "FAIL  ANTHROPIC_API_KEY" in out.stdout


def test_reusing_the_macs_secret_fails(tmp_path):
    out = _run(tmp_path, GOOD, {"MAC_JWT_SECRET": "j" * 64})
    assert out.returncode == 1
    assert "same as the Mac's" in out.stdout


def test_missing_extras_only_warn(tmp_path):
    text = "\n".join(l for l in GOOD.splitlines() if not l.startswith(("SMTP_HOST", "ADMIN_EMAILS")))
    out = _run(tmp_path, text)
    assert out.returncode == 0
    assert "WARN  ADMIN_EMAILS" in out.stdout and "WARN  SMTP_HOST" in out.stdout


def test_a_data_folder_owned_by_someone_else_fails(tmp_path):
    out = _run(tmp_path, GOOD, {"PREFLIGHT_UID": "10001"} if os.getuid() != 10001 else {"PREFLIGHT_UID": "0"})
    assert out.returncode == 1
    assert "chown -R 10001:10001" in out.stdout


def test_open_sign_up_fails(tmp_path):
    out = _run(tmp_path, GOOD.replace('SIGNUP_EMAILS="tester@deepu.test"\n', ""))
    assert out.returncode == 1
    assert "FAIL  SIGNUP_EMAILS" in out.stdout
