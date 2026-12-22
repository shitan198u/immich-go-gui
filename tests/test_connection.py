import socket
from unittest.mock import MagicMock, patch

import pytest
import requests

from core.network import check_preflight_server_connection
from core.network import test_immich_connection as run_test_immich_connection


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Resolve every hostname to a public address so the address guard passes."""
    monkeypatch.setattr(
        "core.network.socket.getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))
        ],
    )


def test_network_connection_success():
    with patch("requests.Session.request") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": "v1.100.0"}
        mock_get.return_value = mock_resp

        res = run_test_immich_connection("http://localhost:2283", "secret_key")
        assert res.ok is True
        assert res.status_code == 200
        assert "v1.100.0" in res.message
        assert res.server_version == "v1.100.0"


def test_network_connection_auth_failure():
    with patch("requests.Session.request") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_get.return_value = mock_resp

        res = run_test_immich_connection("http://localhost:2283", "bad_key")
        assert res.ok is False
        assert res.status_code == 401
        assert "Authentication failed" in res.message


def test_network_connection_ssl_error():
    with patch("requests.Session.request", side_effect=requests.exceptions.SSLError):
        res = run_test_immich_connection("https://localhost:2283", "secret_key")
        assert res.ok is False
        assert "SSL certificate verification failed" in res.message


def test_network_connection_timeout():
    with patch("requests.Session.request", side_effect=requests.exceptions.Timeout):
        res = run_test_immich_connection("http://localhost:2283", "secret_key")
        assert res.ok is False
        assert "timed out" in res.message


def test_check_preflight_server_connection_serverless():
    res = check_preflight_server_connection(
        "archive-folder", {"server": "http://localhost:2283"}
    )
    assert res.ok is True
    assert "Serverless" in res.message


def test_check_preflight_server_connection_success():
    with patch("requests.Session.request") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": "v1.100.0"}
        mock_get.return_value = mock_resp

        res = check_preflight_server_connection(
            "upload-folder", {"server": "http://localhost:2283", "api_key": "key"}
        )
        assert res.ok is True


def test_check_preflight_server_connection_unreachable():
    with patch(
        "requests.Session.request", side_effect=requests.exceptions.ConnectionError
    ):
        res = check_preflight_server_connection(
            "upload-folder", {"server": "http://localhost:2283", "api_key": "key"}
        )
        assert res.ok is False
        assert "Failed to connect to server" in res.message


def test_status_card_reflects_connection_test_failure(gui):
    gui.stacked_widget.setCurrentIndex(0)
    gui.inputs["config"]["server"].setText("http://localhost:2283")
    gui.inputs["config"]["api_key"].setText("key")
    assert gui._conn_test_debounce.isActive()

    with (
        patch(
            "requests.Session.request", side_effect=requests.exceptions.ConnectionError
        ),
        patch("PySide6.QtWidgets.QMessageBox.warning"),
    ):
        gui.on_test_connection_clicked()
        assert not gui._conn_test_debounce.isActive()
        assert gui._last_conn_test_ok is False
        assert "Connection Failed" in gui.status_card.txt_s.text()


def test_serverless_tab_run_enabled_after_connection_failure(gui):
    gui._last_conn_test_ok = False
    gui.stacked_widget.setCurrentIndex(2)
    gui.archive_tabs.setCurrentIndex(0)
    gui.inputs["archive-folder"]["path"].setText("/src")
    gui.inputs["archive-folder"]["write-to"].setText("/dst")
    gui.update_status()
    assert gui.btn_run.isEnabled() is True
    assert gui.btn_dry_run.isEnabled() is True


def test_auto_test_connection_discards_stale_results(gui):
    from core.network import ConnectionTestResult

    gui.inputs["config"]["server"].setText("http://localhost:2283")
    gui.inputs["config"]["api_key"].setText("secret")
    params = gui._current_conn_params()
    gui._pending_conn_params = params
    gui._conn_test_gen = 5
    gui._last_conn_test_ok = True
    gui._on_auto_conn_finished(4, ConnectionTestResult(ok=False, message="stale"))
    assert gui._last_conn_test_ok is True

    # Editing URL invalidates generation immediately before debounce fires
    gui.inputs["config"]["server"].setText("http://changed:2283")
    gui._on_auto_conn_finished(5, ConnectionTestResult(ok=True, message="old-url"))
    assert gui._last_conn_test_ok is None

    cur_gen = gui._next_conn_generation(gui._current_conn_params())
    gui._on_auto_conn_finished(
        cur_gen, ConnectionTestResult(ok=False, message="current")
    )
    assert gui._last_conn_test_ok is False


def test_connection_redirect_is_aborted():
    with patch("requests.Session.request") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 302
        mock_get.return_value = mock_resp

        res = run_test_immich_connection("http://example.com:2283", "secret_key")

    assert res.ok is False
    assert "redirected" in res.message
    assert mock_get.call_count == 1
    assert mock_get.call_args.kwargs["allow_redirects"] is False


def test_connection_private_address_blocked_before_request(monkeypatch):
    monkeypatch.setattr(
        "core.network.socket.getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))
        ],
    )
    with patch("requests.Session.request") as mock_get:
        res = run_test_immich_connection("http://metadata.internal:2283", "secret_key")

    assert res.ok is False
    assert "private or local address" in res.message
    mock_get.assert_not_called()


def test_connection_literal_private_ip_blocked_before_request():
    with patch("requests.Session.request") as mock_get:
        res = run_test_immich_connection("http://169.254.169.254", "k")

    assert res.ok is False
    assert "private or local address" in res.message
    mock_get.assert_not_called()


def test_connection_userinfo_url_rejected_before_request():
    with patch("requests.Session.request") as mock_get:
        res = run_test_immich_connection("https://user:pass@host/", "k")

    assert res.ok is False
    assert "username or password" in res.message
    mock_get.assert_not_called()


def test_connection_unresolvable_host_blocked(monkeypatch):
    def _fail(*a, **k):
        raise OSError("name resolution failed")

    monkeypatch.setattr("core.network.socket.getaddrinfo", _fail)
    with patch("requests.Session.request") as mock_get:
        res = run_test_immich_connection("http://no-such-host.invalid", "k")

    assert res.ok is False
    assert "Could not resolve server hostname" in res.message
    mock_get.assert_not_called()


def test_connection_mixed_dns_answer_blocked(monkeypatch):
    """One private + one public address must still be rejected."""
    monkeypatch.setattr(
        "core.network.socket.getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ],
    )
    with patch("requests.Session.request") as mock_get:
        res = run_test_immich_connection("http://mixed.example.com:2283", "k")

    assert res.ok is False
    assert "private or local address" in res.message
    mock_get.assert_not_called()


def test_connection_allow_local_permits_loopback():
    with patch("requests.Session.request") as mock_get:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": "v1.100.0"}
        mock_get.return_value = mock_resp

        res = run_test_immich_connection("http://127.0.0.1:2283", "k", allow_local=True)

    assert res.ok is True
    assert mock_get.call_count == 1


def test_pinned_connection_dials_only_validated_ip():
    from core.network import _make_pinned_connection_classes

    http_cls, _https_cls = _make_pinned_connection_classes(("93.184.216.34",))
    conn = http_cls("example.com", 2283)
    assert conn._pinned_ips == ("93.184.216.34",)


def test_canonical_hostname_idna_encodes_unicode():
    from core.network import _canonical_hostname

    assert _canonical_hostname("faß.de") == "xn--fa-hia.de"
    assert _canonical_hostname("xn--fa-hia.de") == "xn--fa-hia.de"
    assert _canonical_hostname("127.0.0.1") == "127.0.0.1"
    assert _canonical_hostname("example.com.") == "example.com"
    assert _canonical_hostname("") is None


def test_connection_preserves_path_prefix_and_ipv6_brackets():
    from unittest.mock import MagicMock, patch

    from core.network import test_immich_connection

    with patch("requests.Session.request") as mock_req:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": "v1.0.0"}
        mock_req.return_value = mock_resp
        res = test_immich_connection(
            "https://photos.example/immich", "k", allow_local=True
        )
    assert res.ok is True
    assert mock_req.call_args.args[1] == (
        "https://photos.example/immich/api/server/about"
    )

    with patch("requests.Session.request") as mock_req:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": "v1.0.0"}
        mock_req.return_value = mock_resp
        res = test_immich_connection("http://[::1]:2283", "k", allow_local=True)
    assert res.ok is True
    assert mock_req.call_args.args[1] == "http://[::1]:2283/api/server/about"


def test_pinned_connection_falls_back_to_next_address(monkeypatch):
    """A dead first address must fall through to the next validated one."""
    # The autouse _public_dns fixture hijacks socket.getaddrinfo module-wide;
    # restore the real resolver so create_connection dials literal IPs.
    monkeypatch.undo()
    import socket as _socket
    import threading

    from core.network import _make_pinned_connection_classes

    listener = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    listener.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    threading.Thread(target=lambda: listener.accept(), daemon=True).start()
    try:
        http_cls, _ = _make_pinned_connection_classes(("10.255.255.1", "127.0.0.1"))
        conn = http_cls("example.com", port, timeout=2)
        sock = conn._new_conn()
        assert sock.getpeername()[0] == "127.0.0.1"
        sock.close()
    finally:
        listener.close()
