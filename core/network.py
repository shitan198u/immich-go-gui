"""Network diagnostic helpers for Immich-Go GUI.

Pure Python module, Qt-free.
"""

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from .validation import validate_server_url


@dataclass
class ConnectionTestResult:
    ok: bool
    message: str
    status_code: int | None = None
    server_version: str | None = None


def normalize_server_url(url: str) -> str:
    """Ensure server URL has scheme and no trailing slash."""
    url = url.strip()
    if not url:
        return ""
    if not (url.startswith(("http://", "https://"))):
        url = "http://" + url
    return url.rstrip("/")


def _canonical_hostname(host: str) -> str | None:
    """IDNA-encode *host* so validation and the request use the same name.

    Returns ``None`` for empty or un-encodable hosts. Literal IPs pass
    through unchanged.
    """
    host = host.strip().rstrip(".")
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return host
    try:
        import idna

        return idna.encode(host, uts46=True).decode("ascii")
    except (UnicodeError, ValueError, idna.IDNAError):
        return None


def _resolve_addresses(host: str) -> list[str] | None:
    """Return resolved IP literals for *host*, or ``None`` if unresolvable.

    Literal IPs are returned directly without a DNS lookup.
    """
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    addresses: list[str] = []
    for *_rest, sockaddr in infos:
        addr = str(sockaddr[0])
        if addr not in addresses:
            addresses.append(addr)
    return addresses or None


def _is_non_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return True
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)


def _host_is_private_or_local(host: str) -> bool | None:
    """True when any resolved address for *host* is private/local.

    Returns ``None`` when the hostname cannot be resolved. A mixed answer
    (one public, one private) is treated as untrusted.
    """
    addresses = _resolve_addresses(host)
    if addresses is None:
        return None
    return any(_is_non_public_address(addr) for addr in addresses)


class _PinnedHTTPConnection:
    """Marker mixin: dials only validated addresses instead of resolving.

    ``host`` stays the real hostname, so the HTTP Host header, TLS SNI and
    certificate verification all use the original name; only the TCP
    endpoint is pinned to the validated addresses, tried in order.
    """

    _pinned_ips: tuple[str, ...] = ()
    host: str  # provided by the urllib3 connection base class
    port: int
    timeout: float | None
    source_address: tuple[str, int] | None
    socket_options: list[tuple[int, int, int | bytes]] | None

    def _new_conn(self):  # type: ignore[no-untyped-def]
        import urllib3.connection as _conn
        from urllib3.exceptions import (
            ConnectTimeoutError,
            NameResolutionError,
            NewConnectionError,
        )

        if not self._pinned_ips:
            return super()._new_conn()  # type: ignore[attr-defined, misc]  # ty: ignore[missing-attribute]
        last_exc: OSError | None = None
        for pinned_ip in self._pinned_ips:
            try:
                return _conn.connection.create_connection(
                    (pinned_ip, self.port),  # type: ignore[arg-type]
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except OSError as exc:
                last_exc = exc
        assert last_exc is not None
        if isinstance(last_exc, socket.gaierror):
            raise NameResolutionError(self.host, self, last_exc) from last_exc  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        if isinstance(last_exc, socket.timeout):
            raise ConnectTimeoutError(
                self,
                f"Connection to {self.host} timed out.",  # type: ignore[arg-type]
            ) from last_exc
        raise NewConnectionError(  # type: ignore[arg-type]
            self,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
            f"Failed to establish a new connection: {last_exc}",
        ) from last_exc


def _make_pinned_connection_classes(pinned_ips: tuple[str, ...]) -> tuple[type, type]:  # type: ignore[return]
    """Build HTTP/HTTPS connection classes dialing only *pinned_ips*."""
    import urllib3.connection as _conn

    class _PinnedHTTP(_PinnedHTTPConnection, _conn.HTTPConnection):
        _pinned_ips = pinned_ips

    class _PinnedHTTPS(_PinnedHTTPConnection, _conn.HTTPSConnection):
        _pinned_ips = pinned_ips

    return _PinnedHTTP, _PinnedHTTPS


def _pinned_get(requests, url, headers, *, verify, timeout, pinned_ips):
    """GET *url* through a Session whose pools dial only *pinned_ips*."""
    from requests.adapters import HTTPAdapter
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

    http_cls, https_cls = _make_pinned_connection_classes(tuple(pinned_ips))

    class _PinnedHTTPPool(HTTPConnectionPool):
        ConnectionCls = http_cls  # type: ignore[assignment]  # ty: ignore[invalid-assignment]

    class _PinnedHTTPSPool(HTTPSConnectionPool):
        ConnectionCls = https_cls  # type: ignore[assignment]  # ty: ignore[invalid-assignment]

    class _PinnedAdapter(HTTPAdapter):
        def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
            super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
            self.poolmanager.pool_classes_by_scheme = {  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
                "http": _PinnedHTTPPool,
                "https": _PinnedHTTPSPool,
            }

    session = requests.Session()
    session.trust_env = False
    session.mount("http://", _PinnedAdapter())
    session.mount("https://", _PinnedAdapter())
    try:
        return session.request(
            "GET",
            url,
            headers=headers,
            verify=verify,
            timeout=timeout,
            allow_redirects=False,
        )
    finally:
        session.close()


def test_immich_connection(
    server_url: str,
    api_key: str,
    skip_ssl: bool = False,
    timeout: float = 6.0,
    allow_local: bool = False,
) -> ConnectionTestResult:
    """Test connectivity and API key validity against an Immich server.

    Does not leak or log the API key.

    By default, hosts resolving to any private/loopback/link-local/reserved
    address are rejected before any request, and the request is pinned to
    the first validated address so a DNS rebinding between the check and the
    connection cannot redirect it. ``allow_local`` skips the address check
    for servers the user explicitly configured (GUI) or that the e2e
    harness provisions on loopback.
    """
    clean_url = normalize_server_url(server_url)
    if not clean_url:
        return ConnectionTestResult(ok=False, message="Server URL is empty")

    ok, err = validate_server_url(clean_url)
    if not ok:
        return ConnectionTestResult(ok=False, message=err or "Invalid server URL")

    if not api_key:
        return ConnectionTestResult(ok=False, message="API key is empty")

    try:
        import requests
    except Exception as exc:
        return ConnectionTestResult(
            ok=False, message=f"Failed to load HTTP client: {exc}"
        )

    host = _canonical_hostname(urlsplit(clean_url).hostname or "")
    if not host:
        return ConnectionTestResult(
            ok=False, message="Server URL hostname is missing or invalid."
        )
    # Rebuild the request URL from the canonical hostname so validation
    # and the pinned request always target the same name (IDNA).
    parts = urlsplit(clean_url)
    authority_host = f"[{host}]" if ":" in host else host
    netloc = authority_host
    if parts.port is not None:
        netloc = f"{authority_host}:{parts.port}"
    clean_url = f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"
    addresses = _resolve_addresses(host)
    if addresses is None:
        return ConnectionTestResult(
            ok=False, message="Could not resolve server hostname."
        )
    if not allow_local and any(_is_non_public_address(addr) for addr in addresses):
        return ConnectionTestResult(
            ok=False,
            message="Server URL resolves to a private or local address.",
        )
    target_endpoint = f"{clean_url}/api/server/about"

    headers = {
        "x-api-key": api_key,
        "Accept": "application/json",
    }

    try:
        response = _pinned_get(
            requests,
            target_endpoint,
            headers,
            verify=not skip_ssl,
            timeout=timeout,
            pinned_ips=addresses,
        )
        status_code = response.status_code
        if 300 <= status_code < 400:
            return ConnectionTestResult(
                ok=False,
                message="Server redirected to another host — connection test aborted.",
                status_code=status_code,
            )
        if status_code == 200:
            version = None
            try:
                data = response.json()
                if isinstance(data, dict):
                    version = data.get("version") or data.get("serverVersion")
            except Exception:
                pass
            msg = "Successfully connected to Immich server"
            if version:
                msg += f" (Version: {version})"
            return ConnectionTestResult(
                ok=True,
                message=msg,
                status_code=200,
                server_version=version,
            )
        if status_code in (401, 403):
            return ConnectionTestResult(
                ok=False,
                message=f"Authentication failed (HTTP {status_code}). Please verify your API key.",
                status_code=status_code,
            )
        if status_code == 404:
            return ConnectionTestResult(
                ok=False,
                message="Server responded (HTTP 404), but the Immich API endpoint '/api/server/about' was not found.",
                status_code=404,
            )
        return ConnectionTestResult(
            ok=False,
            message=f"Server returned status code {status_code}.",
            status_code=status_code,
        )

    except requests.exceptions.SSLError:
        return ConnectionTestResult(
            ok=False,
            message="SSL certificate verification failed. Enable 'Skip SSL verification' if using self-signed certificates.",
        )
    except requests.exceptions.Timeout:
        return ConnectionTestResult(
            ok=False,
            message=f"Connection timed out after {timeout} seconds. Check server URL and network connection.",
        )
    except requests.exceptions.ConnectionError:
        return ConnectionTestResult(
            ok=False,
            message="Failed to connect to server. Verify server URL and network accessibility.",
        )
    except Exception as e:
        return ConnectionTestResult(
            ok=False,
            message=f"Unexpected connection error: {e!s}",
        )


def check_preflight_server_connection(
    tab_key: str,
    config_state: dict,
    tab_state: dict | None = None,
    timeout: float = 3.0,
) -> ConnectionTestResult:
    """Pre-flight check for server connectivity before execution.

    Only runs if tab_key is in SERVER_REQUIRED_TABS.
    """
    from core.cli_schema import SERVER_REQUIRED_TABS

    if tab_key not in SERVER_REQUIRED_TABS:
        return ConnectionTestResult(
            ok=True, message="Serverless command — no server required."
        )

    srv_url = config_state.get("server", "")
    api_key = config_state.get("api_key", "")
    skip_ssl = bool(config_state.get("skip-ssl", False))

    res = test_immich_connection(
        srv_url, api_key, skip_ssl=skip_ssl, timeout=timeout, allow_local=True
    )
    if not res.ok:
        return res

    if tab_key == "upload-immich" and tab_state:
        from_srv = tab_state.get("from-server", "")
        from_key = tab_state.get("from-api-key", "")
        from_ssl = bool(tab_state.get("from-skip-ssl", False))
        if from_srv and from_key:
            from_res = test_immich_connection(
                from_srv,
                from_key,
                skip_ssl=from_ssl,
                timeout=timeout,
                allow_local=True,
            )
            if not from_res.ok:
                return ConnectionTestResult(
                    ok=False,
                    message=f"Source server ('{from_srv}') connection failed: {from_res.message}",
                    status_code=from_res.status_code,
                )

    return res
