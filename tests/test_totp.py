"""Two-step login: the RFC 6238 implementation and the login routes that use it."""

import base64
import json
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from api import create_app, totp
from api.auth import RateLimiter, account_generation, hash_password, password_generation

_AUTH_MODULE = "api.routers.auth"
# RFC 6238 Appendix B: the SHA-1 seed is the ASCII string "12345678901234567890".
_RFC_SECRET = base64.b32encode(b"12345678901234567890").decode("ascii")
_SECRET = totp.generate_secret()


@pytest.fixture(autouse=True)
def _fresh_replay_state():
    with mock.patch.object(totp, "_last_accepted_step", {}):
        yield


def _now_code(secret=_SECRET, offset_steps=0):
    return totp.code_at(secret, totp.current_step() + offset_steps)


class TestTotpAlgorithm:

    @pytest.mark.parametrize("unix_time, eight_digits", [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
    ])
    def test_rfc6238_sha1_vectors(self, unix_time, eight_digits):
        assert totp.code_at(_RFC_SECRET, totp.current_step(unix_time)) == eight_digits[-6:]

    def test_generated_secret_is_160_bit_base32(self):
        secret = totp.generate_secret()
        assert totp.is_valid_secret(secret)
        assert len(base64.b32decode(secret + "=" * (-len(secret) % 8))) == 20
        assert secret != totp.generate_secret()

    def test_accepts_current_and_adjacent_steps(self):
        now = 1_800_000_000
        step = totp.current_step(now)
        for offset in (-1, 0, 1):
            with mock.patch.object(totp, "_last_accepted_step", {}):
                assert totp.verify_code(_RFC_SECRET, totp.code_at(_RFC_SECRET, step + offset), now=now)

    def test_rejects_codes_outside_the_drift_window(self):
        now = 1_800_000_000
        step = totp.current_step(now)
        assert not totp.verify_code(_RFC_SECRET, totp.code_at(_RFC_SECRET, step - 2), now=now)
        assert not totp.verify_code(_RFC_SECRET, totp.code_at(_RFC_SECRET, step + 2), now=now)

    def test_a_code_cannot_be_used_twice(self):
        now = 1_800_000_000
        code = totp.code_at(_RFC_SECRET, totp.current_step(now))
        assert totp.verify_code(_RFC_SECRET, code, now=now)
        assert not totp.verify_code(_RFC_SECRET, code, now=now)

    def test_an_older_code_is_refused_after_a_newer_one(self):
        now = 1_800_000_000
        step = totp.current_step(now)
        assert totp.verify_code(_RFC_SECRET, totp.code_at(_RFC_SECRET, step), now=now)
        assert not totp.verify_code(_RFC_SECRET, totp.code_at(_RFC_SECRET, step - 1), now=now)

    def test_spaces_in_the_typed_code_are_ignored(self):
        now = 1_800_000_000
        code = totp.code_at(_RFC_SECRET, totp.current_step(now))
        assert totp.verify_code(_RFC_SECRET, f" {code[:3]} {code[3:]} ", now=now)

    @pytest.mark.parametrize("code", [None, "", "12345", "1234567", "12a456", "１２３４５６"])
    def test_malformed_codes_are_refused(self, code):
        assert not totp.verify_code(_RFC_SECRET, code)

    @pytest.mark.parametrize("secret", ["", "not base32!", "ABCDEFGH"])
    def test_unusable_secrets_never_verify(self, secret):
        assert not totp.verify_code(secret, "123456")

    def test_secret_formatting_is_normalized(self):
        now = 1_800_000_000
        spaced = " ".join(_RFC_SECRET[i:i + 4] for i in range(0, len(_RFC_SECRET), 4)).lower()
        assert totp.verify_code(spaced, totp.code_at(_RFC_SECRET, totp.current_step(now)), now=now)

    def test_provisioning_uri(self):
        uri = totp.provisioning_uri("abcd efgh ijkl mnop", "alice")
        assert uri.startswith("otpauth://totp/Facet%3Aalice?")
        assert "secret=ABCDEFGHIJKLMNOP" in uri
        assert "issuer=Facet" in uri and "digits=6" in uri and "period=30" in uri


def _client():
    return TestClient(create_app())


class TestLegacyTwoStepLogin:

    @pytest.fixture(autouse=True)
    def _patch(self):
        viewer_cfg = {"password": "pw", "edition_password": "ed", "totp_secret": _SECRET, "features": {}}
        with (
            mock.patch(f"{_AUTH_MODULE}.VIEWER_CONFIG", viewer_cfg),
            mock.patch("api.auth.VIEWER_CONFIG", viewer_cfg),
            mock.patch(f"{_AUTH_MODULE}.is_multi_user_enabled", return_value=False),
            mock.patch("api.auth.is_multi_user_enabled", return_value=False),
            mock.patch(f"{_AUTH_MODULE}._login_limiter", RateLimiter(max_attempts=100, window_seconds=60)),
            mock.patch(f"{_AUTH_MODULE}.upgrade_legacy_password") as upgrade,
        ):
            self.upgrade = upgrade
            yield

    def test_status_reports_the_code_requirement(self):
        assert _client().get("/api/auth/status").json()["totp_required"] is True

    def test_password_without_code_is_refused(self):
        resp = _client().post("/api/auth/login", json={"password": "pw"})
        assert resp.status_code == 401
        self.upgrade.assert_not_called()

    def test_wrong_code_answers_like_a_wrong_password(self):
        client = _client()
        wrong_code = client.post("/api/auth/login", json={"password": "pw", "totp_code": "000000"})
        wrong_password = client.post("/api/auth/login", json={"password": "nope", "totp_code": _now_code()})
        assert wrong_code.status_code == wrong_password.status_code == 401
        assert wrong_code.json() == wrong_password.json()

    def test_password_and_code_sign_in_once(self):
        client = _client()
        code = _now_code()
        resp = client.post("/api/auth/login", json={"password": "pw", "totp_code": code})
        assert resp.status_code == 200
        assert "access_token" in resp.json()
        self.upgrade.assert_called_once()
        replay = client.post("/api/auth/login", json={"password": "pw", "totp_code": code})
        assert replay.status_code == 401

    def test_edition_unlock_needs_the_code_too(self):
        client = _client()
        assert client.post("/api/auth/edition/login", json={"password": "ed"}).status_code == 401
        resp = client.post("/api/auth/edition/login", json={"password": "ed", "totp_code": _now_code()})
        assert resp.status_code == 200

    def test_enabling_totp_ages_out_older_sessions(self):
        with_secret = password_generation("password")
        with mock.patch("api.auth.VIEWER_CONFIG", {"password": "pw", "totp_secret": ""}):
            without_secret = password_generation("password")
        assert with_secret != without_secret


class TestLegacyWithoutTotp:

    def test_status_reports_no_code_and_password_alone_signs_in(self):
        viewer_cfg = {"password": "pw", "edition_password": "", "totp_secret": "", "features": {}}
        with (
            mock.patch(f"{_AUTH_MODULE}.VIEWER_CONFIG", viewer_cfg),
            mock.patch("api.auth.VIEWER_CONFIG", viewer_cfg),
            mock.patch(f"{_AUTH_MODULE}.is_multi_user_enabled", return_value=False),
            mock.patch("api.auth.is_multi_user_enabled", return_value=False),
            mock.patch(f"{_AUTH_MODULE}._login_limiter", RateLimiter(max_attempts=100, window_seconds=60)),
            mock.patch(f"{_AUTH_MODULE}.upgrade_legacy_password"),
        ):
            client = _client()
            assert client.get("/api/auth/status").json()["totp_required"] is False
            assert client.post("/api/auth/login", json={"password": "pw"}).status_code == 200


class TestMultiUserTwoStepLogin:

    _USERS = {
        "alice": {"password_hash": hash_password("a-pw"), "role": "admin", "totp_secret": _SECRET},
        "bob": {"password_hash": hash_password("b-pw"), "role": "user"},
    }

    @pytest.fixture(autouse=True)
    def _patch(self):
        viewer_cfg = {"password": "", "edition_password": "", "features": {}}
        with (
            mock.patch(f"{_AUTH_MODULE}.VIEWER_CONFIG", viewer_cfg),
            mock.patch("api.auth.VIEWER_CONFIG", viewer_cfg),
            mock.patch(f"{_AUTH_MODULE}.is_multi_user_enabled", return_value=True),
            mock.patch("api.auth.is_multi_user_enabled", return_value=True),
            mock.patch(f"{_AUTH_MODULE}.get_user_config", side_effect=self._USERS.get),
            mock.patch("api.auth.get_user_config", side_effect=self._USERS.get),
            mock.patch("api.config.get_user_configs", return_value=self._USERS),
            mock.patch(f"{_AUTH_MODULE}._login_limiter", RateLimiter(max_attempts=100, window_seconds=60)),
        ):
            yield

    def test_status_shows_the_code_field_when_any_account_needs_it(self):
        assert _client().get("/api/auth/status").json()["totp_required"] is True

    def test_account_with_totp_needs_a_valid_code(self):
        client = _client()
        body = {"username": "alice", "password": "a-pw"}
        assert client.post("/api/auth/login", json=body).status_code == 401
        assert client.post("/api/auth/login", json={**body, "totp_code": "000000"}).status_code == 401
        assert client.post("/api/auth/login", json={**body, "totp_code": _now_code()}).status_code == 200

    def test_account_without_totp_ignores_the_code_field(self):
        client = _client()
        resp = client.post("/api/auth/login", json={"username": "bob", "password": "b-pw", "totp_code": ""})
        assert resp.status_code == 200

    def test_account_generation_covers_the_secret(self):
        user = dict(self._USERS["alice"])
        before = account_generation(user)
        user["totp_secret"] = totp.generate_secret()
        assert account_generation(user) != before
        user["totp_secret"] = ""
        assert account_generation(user) == account_generation(
            {"password_hash": user["password_hash"], "role": user["role"]})


@pytest.fixture()
def cli_config(tmp_path, monkeypatch):
    import database as database_module

    path = tmp_path / "scoring_config.json"
    path.write_text(json.dumps({"viewer": {"password": "pw"}, "users": {"shared_directories": []}}))
    monkeypatch.setattr(database_module, "CONFIG_PATH", str(path))
    return path


def _saved_viewer_secret(path):
    return json.loads(path.read_text()).get("viewer", {}).get("totp_secret", "")


class TestTotpCli:

    def test_setup_saves_the_secret_only_after_a_valid_code(self, cli_config):
        import database as database_module

        secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        with (
            mock.patch("api.totp.generate_secret", return_value=secret),
            mock.patch("builtins.input", side_effect=["000000", _now_code(secret)]),
        ):
            database_module.setup_totp()
        assert _saved_viewer_secret(cli_config) == secret

    def test_cancelled_or_failed_setup_changes_nothing(self, cli_config):
        import database as database_module

        with mock.patch("builtins.input", side_effect=["000000", "111111", "222222"]):
            with pytest.raises(SystemExit) as failed:
                database_module.setup_totp()
        assert failed.value.code == 1
        with mock.patch("builtins.input", return_value=""):
            with pytest.raises(SystemExit):
                database_module.setup_totp()
        assert _saved_viewer_secret(cli_config) == ""

    def test_setup_refuses_an_install_without_a_password(self, cli_config):
        import database as database_module

        cli_config.write_text(json.dumps({"users": {"shared_directories": []}}))
        with pytest.raises(SystemExit) as refused:
            database_module.setup_totp()
        assert refused.value.code == 1

    def test_multi_user_setup_needs_an_existing_user(self, cli_config):
        import database as database_module

        cli_config.write_text(json.dumps({"users": {
            "shared_directories": [], "alice": {"password_hash": "x", "role": "user"}}}))
        with pytest.raises(SystemExit):
            database_module.setup_totp()
        with pytest.raises(SystemExit):
            database_module.setup_totp("nobody")
        secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        with (
            mock.patch("api.totp.generate_secret", return_value=secret),
            mock.patch("builtins.input", return_value=_now_code(secret)),
        ):
            database_module.setup_totp("alice")
        assert json.loads(cli_config.read_text())["users"]["alice"]["totp_secret"] == secret

    def test_disable_clears_the_secret(self, cli_config):
        import database as database_module

        cli_config.write_text(json.dumps({"viewer": {"password": "pw", "totp_secret": _SECRET}}))
        database_module.disable_totp()
        assert _saved_viewer_secret(cli_config) == ""

    def test_totp_commands_do_not_touch_the_library(self):
        import argparse

        import database as database_module

        for name in ("setup_totp", "disable_totp"):
            args = argparse.Namespace(**{name: True}, dry_run=False)
            assert not database_module._is_default_init(args)
            assert database_module._hold_library_lock(args) is None
