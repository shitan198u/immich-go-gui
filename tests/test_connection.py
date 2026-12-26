import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import pytest
import requests

from core.network import check_preflight_server_connection
from core.network import test_immich_connection as run_test_immich_connection

_REAL_SESSION_REQUEST = requests.Session.request
_REAL_GETADDRINFO = socket.getaddrinfo


def _mock_json_response(payload: dict, status_code: int = 200) -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.json.return_value = payload
    mock_resp.iter_content.return_value = [json.dumps(payload).encode("utf-8")]
    return mock_resp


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
        mock_get.return_value = _mock_json_response({"version": "v1.100.0"})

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
        mock_get.return_value = _mock_json_response({"version": "v1.100.0"})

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
    assert "redirect" in res.message.lower()
    assert "302" in res.message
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
        mock_get.return_value = _mock_json_response({"version": "v1.100.0"})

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
    assert _canonical_hostname("immich_server") == "immich_server"
    assert _canonical_hostname("EXAMPLE.COM.") == "example.com"
    assert _canonical_hostname("127.0.0.1") == "127.0.0.1"
    assert _canonical_hostname("example.com.") == "example.com"
    assert _canonical_hostname("") is None


def test_resolve_addresses_preserves_ipv6_scope_id(monkeypatch):
    from core.network import _resolve_addresses

    monkeypatch.setattr(
        "core.network.socket.getaddrinfo",
        lambda host, port, family=0, type=0, *a, **k: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 0, 0, 3)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 0, 0, 3)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 0, 0, 7)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::2", 0, 0, 0)),
        ],
    )
    assert _resolve_addresses("nas.local") == ["fe80::1%3", "fe80::1%7", "fe80::2"]


def test_connection_streaming_transport_error_fails():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_content.side_effect = requests.exceptions.ChunkedEncodingError(
        "truncated body"
    )
    with patch("requests.Session.request", return_value=mock_resp):
        res = run_test_immich_connection("https://photos.example", "k")
    assert res.ok is False
    assert "truncated body" in res.message
    mock_resp.close.assert_called_once()


def test_connection_invalid_json_still_succeeds():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_content.return_value = [b"not-json"]
    with patch("requests.Session.request", return_value=mock_resp):
        res = run_test_immich_connection("https://photos.example", "k")
    assert res.ok is True
    assert res.server_version is None
    mock_resp.close.assert_called_once()


def test_connection_preserves_path_prefix_and_ipv6_brackets():
    from core.network import test_immich_connection

    with patch("requests.Session.request") as mock_req:
        mock_req.return_value = _mock_json_response({"version": "v1.0.0"})
        res = test_immich_connection("https://photos.example/immich", "k")
    assert res.ok is True
    assert mock_req.call_args.args[1] == (
        "https://photos.example/immich/api/server/about"
    )

    with patch("requests.Session.request") as mock_req:
        mock_req.return_value = _mock_json_response({"version": "v1.0.0"})
        res = test_immich_connection("http://[::1]:2283", "k", allow_local=True)
    assert res.ok is True
    assert mock_req.call_args.args[1] == "http://[::1]:2283/api/server/about"


def test_pinned_connection_falls_back_to_next_address():
    """A dead first address must fall through deterministically to the next."""
    from core.network import _make_pinned_connection_classes

    attempted: list[tuple[str, int]] = []
    sentinel = object()

    def _fake_create_conn(addr, timeout, source_address=None, socket_options=None):
        attempted.append(addr)
        if addr[0] == "::1":
            raise OSError("network unreachable")
        return sentinel

    http_cls, _ = _make_pinned_connection_classes(("::1", "127.0.0.1"))
    conn = http_cls("example.com", 2283, timeout=2)
    with patch("urllib3.connection.connection.create_connection", _fake_create_conn):
        assert conn._new_conn() is sentinel
    assert attempted == [("::1", 2283), ("127.0.0.1", 2283)]


def test_resolve_addresses_real_localhost_and_dedupe(monkeypatch):
    """Real getaddrinfo arg order works for localhost (regression for 36f3e1b)."""
    from core.network import _resolve_addresses

    monkeypatch.undo()
    addrs = _resolve_addresses("localhost")
    assert addrs is not None
    assert any(a in ("127.0.0.1", "::1") for a in addrs)

    seen_args: list[tuple] = []

    def _dup_dns(host, port, family=0, type=0, *a, **k):
        seen_args.append((host, port, family, type))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1::248", 0)),
        ]

    monkeypatch.setattr("core.network.socket.getaddrinfo", _dup_dns)
    assert _resolve_addresses("example.com") == [
        "93.184.216.34",
        "2606:2800:220:1::248",
    ]
    assert seen_args == [("example.com", None, socket.AF_UNSPEC, socket.SOCK_STREAM)]


def test_pinned_http_end_to_end_local_server(monkeypatch):
    """Exercise the real _PinnedAdapter stack against a local HTTP server."""
    received: list[tuple[str, str, str]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(
                (
                    self.path,
                    self.headers.get("Host", ""),
                    self.headers.get("x-api-key", ""),
                )
            )
            if self.path == "/redir/api/server/about":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/other")
                self.end_headers()
                return
            body = json.dumps({"version": "v1.123.0"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _immich_local_only(host, port, family=0, type=0, *a, **k):
        if host == "immich.local":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        if host == "127.0.0.1":
            return _REAL_GETADDRINFO(host, port, family, type, *a, **k)
        raise AssertionError(f"Unexpected DNS lookup during pinned request: {host}")

    monkeypatch.setattr("core.network.socket.getaddrinfo", _immich_local_only)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setattr(requests.Session, "request", _REAL_SESSION_REQUEST)
    try:
        res = run_test_immich_connection(
            f"http://immich.local:{port}/immich",
            "api-secret-xyz",
            allow_local=True,
        )
        assert res.ok is True
        assert res.server_version == "v1.123.0"
        assert received[-1] == (
            "/immich/api/server/about",
            f"immich.local:{port}",
            "api-secret-xyz",
        )

        # Redirect is aborted with no follow-up request.
        before = len(received)
        redir_res = run_test_immich_connection(
            f"http://immich.local:{port}/redir",
            "api-secret-xyz",
            allow_local=True,
        )
        assert redir_res.ok is False
        assert redir_res.status_code == 302
        assert len(received) == before + 1
    finally:
        server.shutdown()
        server.server_close()


def test_connection_honors_ca_bundle_and_skip_ssl(monkeypatch, tmp_path):
    ca_file = tmp_path / "homelab-ca.pem"
    ca_file.write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(ca_file))
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)

    with patch("requests.Session.request") as mock_req:
        mock_req.return_value = _mock_json_response({"version": "v1.0.0"})
        res = run_test_immich_connection("https://photos.example", "k")
        assert res.ok is True
        assert mock_req.call_args.kwargs["verify"] == str(ca_file)

        res2 = run_test_immich_connection("https://photos.example", "k", skip_ssl=True)
        assert res2.ok is True
        assert mock_req.call_args.kwargs["verify"] is False


@pytest.mark.parametrize(
    "addr",
    ["127.0.0.1", "100.64.0.1", "100.100.100.200", "224.0.0.1", "ff02::1"],
)
def test_connection_default_denies_non_global_and_multicast(addr):
    url = f"http://[{addr}]:2283" if ":" in addr else f"http://{addr}:2283"
    with patch("requests.Session.request") as mock_req:
        res = run_test_immich_connection(url, "k")
    assert res.ok is False
    assert "private or local address" in res.message
    mock_req.assert_not_called()


def test_connection_preflight_allows_local_target_and_source():
    with patch("requests.Session.request") as mock_req:
        mock_req.return_value = _mock_json_response({"version": "v1.0.0"})
        res = check_preflight_server_connection(
            "upload-immich",
            {"server": "http://127.0.0.1:2283", "api_key": "dst-key"},
            {"from-server": "http://127.0.0.1:2284", "from-api-key": "src-key"},
        )
    assert res.ok is True
    assert mock_req.call_count == 2


def test_connection_idna_and_ipv6_zone_unescape(monkeypatch):
    from core.network import _unescape_ipv6_zone

    assert _unescape_ipv6_zone("fe80::1%25eth0") == "fe80::1%eth0"
    assert _unescape_ipv6_zone("127.0.0.1") == "127.0.0.1"

    seen_hosts: list[str] = []

    def _dns(host, port, family=0, type=0, *a, **k):
        seen_hosts.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr("core.network.socket.getaddrinfo", _dns)
    with patch("requests.Session.request") as mock_req:
        mock_req.return_value = _mock_json_response({"version": "v1.0.0"})
        res = run_test_immich_connection("http://faß.de:2283", "k")
    assert res.ok is True
    assert seen_hosts == ["xn--fa-hia.de"]
    assert mock_req.call_args.args[1] == "http://xn--fa-hia.de:2283/api/server/about"


def test_connection_oversized_response_body_capped(monkeypatch):
    from core import network

    monkeypatch.setattr(network, "MAX_CONNECTION_RESPONSE_BYTES", 32)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_content.return_value = [b'{"version":"' + b"x" * 64 + b'"}']
    with patch("requests.Session.request", return_value=mock_resp):
        res = run_test_immich_connection("https://photos.example", "k")
    assert res.ok is True
    assert res.server_version is None
    mock_resp.close.assert_called_once()


@pytest.mark.parametrize(
    "addr",
    [
        "::ffff:127.0.0.1",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::10.0.0.1",
        "2002:7f00:0001::",
        "2001:0000:4136:e378:8000:63bf:3fff:fdd2",
        "::ffff:0:127.0.0.1",
        "::127.0.0.1",
        "240.0.0.1",
    ],
)
def test_is_non_public_address_blocks_ipv6_transition_and_reserved(addr):
    from core.network import _is_non_public_address

    assert _is_non_public_address(addr) is True


@pytest.mark.parametrize("addr", ["64:ff9b::808:808", "::ffff:8.8.8.8"])
def test_is_non_public_address_allows_public_nat64_and_ipv4_mapped(addr):
    from core.network import _is_non_public_address

    assert _is_non_public_address(addr) is False
