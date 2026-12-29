"""Tests for admin authentication routes."""

import datetime
import io
import zipfile
from unittest.mock import MagicMock, patch

import pytest
import werkzeug
from flask import Flask
from flask_babel import Babel

if not hasattr(werkzeug, "__version__"):
    werkzeug.__version__ = "3.0.0"

from pikaraoke.lib.admin_auth import AdminAuth
from pikaraoke.lib.auth import install_auth_gate, public
from pikaraoke.lib.preference_manager import PreferenceManager
from pikaraoke.routes.admin import admin_bp

PASSWORD = "hunter2"


@pytest.fixture
def auth(tmp_path):
    store = AdminAuth(PreferenceManager(str(tmp_path / "config.ini")))
    store.set_password(PASSWORD)
    return store


@pytest.fixture
def app(auth):
    test_app = Flask(__name__)
    test_app.secret_key = auth.secret_key
    test_app.config["ADMIN_AUTH"] = auth
    test_app.config["SESSION_COOKIE_HTTPONLY"] = True
    test_app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    test_app.permanent_session_lifetime = datetime.timedelta(days=90)
    Babel(test_app)
    test_app.register_blueprint(admin_bp)
    test_app.add_url_rule("/info", "info.info", public(lambda: ""))
    test_app.add_url_rule("/", "home.home", public(lambda: ""))
    install_auth_gate(test_app)
    return test_app


@pytest.fixture
def client(app):
    return app.test_client()


def _login(client, password=PASSWORD):
    return client.post("/auth", data={"admin_password": password})


class TestAdminCookieAttributes:
    """The session cookie carries the attributes that blunt cross-site requests."""

    def test_login_cookie_is_httponly_and_samesite_lax(self, client):
        header = _login(client).headers["Set-Cookie"]

        assert "HttpOnly" in header
        assert "SameSite=Lax" in header

    def test_login_cookie_is_not_secure(self, client):
        """PiKaraoke serves plain HTTP on a LAN; a Secure cookie would never come back."""
        assert "Secure" not in _login(client).headers["Set-Cookie"]

    def test_login_cookie_does_not_contain_the_password(self, client):
        assert PASSWORD not in _login(client).headers["Set-Cookie"]


class TestLogin:
    def test_correct_password_establishes_the_session(self, client, auth):
        _login(client)

        with client.session_transaction() as session:
            assert session["admin"] == auth.session_token

    def test_incorrect_password_does_not(self, client):
        _login(client, "wrong")

        with client.session_transaction() as session:
            assert "admin" not in session

    def test_logout_drops_the_session(self, client):
        _login(client)
        client.post("/logout")

        with client.session_transaction() as session:
            assert "admin" not in session


class TestSetAdminPassword:
    def test_admin_can_change_it_and_stays_logged_in(self, client, auth):
        _login(client)

        client.post("/admin_password", data={"admin_password": "new-one"})

        assert auth.verify("new-one")
        with client.session_transaction() as session:
            assert session["admin"] == auth.session_token

    def test_changing_it_logs_other_devices_out(self, client, app):
        other = app.test_client()
        _login(other)

        _login(client)
        client.post("/admin_password", data={"admin_password": "new-one"})

        assert other.get("/library_stats").status_code == 403

    def test_an_empty_password_clears_it(self, client, auth):
        _login(client)

        client.post("/admin_password", data={"admin_password": ""})

        assert not auth.is_password_set()

    def test_a_non_admin_cannot_change_it(self, client, auth):
        client.post("/admin_password", data={"admin_password": "new-one"})

        assert auth.verify(PASSWORD)


class TestSeparationBenchmark:
    @pytest.fixture
    def karaoke(self):
        k = MagicMock()
        k.benchmarking = False
        k.vocal_separator.profile = {"device": "cpu", "threads": 4, "speed": 3.0}
        with patch("pikaraoke.routes.admin.get_karaoke_instance", return_value=k):
            yield k

    def test_reports_the_profile(self, client, karaoke):
        _login(client)
        data = client.get("/separation_profile").get_json()
        assert data == {"profile": karaoke.vocal_separator.profile, "benchmarking": False}

    def test_starts_a_benchmark(self, client, karaoke):
        _login(client)
        karaoke.run_benchmark.return_value = True
        assert client.post("/benchmark").get_json() == {"status": "started"}

    def test_one_at_a_time(self, client, karaoke):
        _login(client)
        karaoke.run_benchmark.return_value = False
        assert client.post("/benchmark").get_json() == {"status": "already_running"}

    def test_admins_only(self, client, karaoke):
        assert client.post("/benchmark").status_code == 403
        karaoke.run_benchmark.assert_not_called()


class TestDownloadLogs:
    @pytest.fixture(autouse=True)
    def logs(self, tmp_path):
        folder = tmp_path / "logs"
        folder.mkdir()
        (folder / "pikaraoke-20261229-200000-1-1.log").write_text("a crash")
        with patch("pikaraoke.routes.admin.logs_dir", return_value=folder):
            yield

    def test_sends_the_saved_logs_as_a_zip(self, client):
        _login(client)

        response = client.get("/logs")

        assert "attachment" in response.headers["Content-Disposition"]
        with zipfile.ZipFile(io.BytesIO(response.data)) as zipped:
            assert zipped.read("pikaraoke-20261229-200000-1-1.log") == b"a crash"

    def test_admins_only(self, client):
        response = client.get("/logs")

        assert response.status_code == 302
        assert b"a crash" not in response.data
