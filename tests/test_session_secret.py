from __future__ import annotations

import os
import subprocess
import sys
import uuid


def _verify_in_spawned_process(token: str, queue) -> None:
    from webapp.utils import _session_id_from_token

    queue.put(_session_id_from_token(token))


def test_token_signed_in_parent_verifies_in_spawned_worker(tmp_path):
    """Regression: without NETMEDEX_SESSION_SECRET each spawned background-callback
    process generated its own random secret, so tokens failed across processes."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {k: v for k, v in os.environ.items() if k != "NETMEDEX_SESSION_SECRET"}
    env["SAVEDIR"] = str(tmp_path)
    env["PYTHONPATH"] = (
        repo_root if not env.get("PYTHONPATH") else f"{repo_root}{os.pathsep}{env['PYTHONPATH']}"
    )
    code = (
        "import multiprocessing as mp, uuid\n"
        "from webapp.utils import make_session_token\n"
        "from tests.test_session_secret import _verify_in_spawned_process\n"
        "if __name__ == '__main__':\n"
        "    sid = str(uuid.uuid4()); token = make_session_token(sid)\n"
        "    ctx = mp.get_context('spawn'); q = ctx.Queue()\n"
        "    p = ctx.Process(target=_verify_in_spawned_process, args=(token, q)); p.start()\n"
        "    assert q.get(timeout=60) == sid; p.join()\n"
        "    print('ok')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                         cwd=tmp_path, timeout=120)
    assert out.returncode == 0 and "ok" in out.stdout, out.stderr[-2000:]


def test_token_with_wrong_signature_rejected_even_if_session_exists(tmp_path, monkeypatch):
    """A session existing on disk must not stand in for a valid signature --
    otherwise anyone who learns a session id can open that session."""
    import pytest

    from webapp import utils
    from webapp.utils import SessionPathError, _session_id_from_token, make_session_token

    monkeypatch.setattr(utils, "BASE_SAVEDIR", tmp_path)
    monkeypatch.setattr(utils, "_SESSION_SECRET", "secret-old")
    sid = str(uuid.uuid4())
    token = make_session_token(sid)
    (tmp_path / sid).mkdir()
    (tmp_path / sid / "G.pkl").write_bytes(b"dummy")

    monkeypatch.setattr(utils, "_SESSION_SECRET", "secret-new")
    with pytest.raises(SessionPathError):
        _session_id_from_token(token)
    with pytest.raises(SessionPathError):
        _session_id_from_token(f"{sid}.forged")


def test_session_secret_persists_across_restarts(tmp_path):
    """Tokens stay valid after a restart because the secret is kept on disk
    (owner-only), not regenerated."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {k: v for k, v in os.environ.items() if k != "NETMEDEX_SESSION_SECRET"}
    env["SAVEDIR"] = str(tmp_path)
    env["PYTHONPATH"] = (
        repo_root if not env.get("PYTHONPATH") else f"{repo_root}{os.pathsep}{env['PYTHONPATH']}"
    )
    code = "from webapp.utils import _SESSION_SECRET; print(_SESSION_SECRET)"
    runs = [subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                           text=True, cwd=tmp_path, timeout=120) for _ in range(2)]
    secrets_seen = [r.stdout.strip().splitlines()[-1] for r in runs]
    assert all(r.returncode == 0 for r in runs), runs[0].stderr[-2000:]
    assert secrets_seen[0] == secrets_seen[1]
    assert oct((tmp_path / ".session_secret").stat().st_mode & 0o777) == "0o600"


def test_token_signature_mismatch_raises_for_nonexistent_session(tmp_path, monkeypatch):
    import pytest

    from webapp import utils
    from webapp.utils import SessionPathError, _session_id_from_token, make_session_token

    monkeypatch.setattr(utils, "BASE_SAVEDIR", tmp_path)
    monkeypatch.setattr(utils, "_SESSION_SECRET", "secret-old")

    sid = str(uuid.uuid4())
    token = make_session_token(sid)

    # Rotate secret without creating directory on disk
    monkeypatch.setattr(utils, "_SESSION_SECRET", "secret-new")

    with pytest.raises(SessionPathError):
        _session_id_from_token(token)

