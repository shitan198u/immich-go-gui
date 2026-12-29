"""Network diagnostic helpers for Immich-Go GUI.

Pure Python module, Qt-free.
"""

import ipaddress
import json
import os
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from .validation import validate_server_url

MAX_CONNECTION_RESPONSE_BYTES = 1 * 1024 * 1024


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
    if "://" not in url:
        url = "http://" + url
    return url.rstrip("/")


def _unescape_ipv6_zone(address: str) -> str:
    """Unescape RFC 6874 ``%25`` zone-ID separator for socket APIs."""
    if ":" in address and "%25" in address:
        return address.replace("%25", "%", 1)
    return address


def _canonical_hostname(host: str) -> str | None:
    """IDNA-encode *host* so validation and the request use the same name.

    Returns ``None`` for empty or un-encodable hosts. Literal IPs pass
    through unchanged.
    """
    host = host.strip().rstrip(".")
    if not host:
        return None
    try:
        ipaddress.ip_address(_unescape_ipv6_zone(host))
    except ValueError:
        pass
    else:
        return host
    if host.isascii():
        return host.lower()
    try:
        import idna
    except ImportError:
        return None
    try:
        return idna.encode(host, uts46=True).decode("ascii")
    except (UnicodeError, ValueError, idna.IDNAError):
        return None


def _resolve_addresses(host: str) -> list[str] | None:
    """Return resolved IP literals for *host*, or ``None`` if unresolvable.

    Literal IPs are returned directly without a DNS lookup.
    """
    unescaped = _unescape_ipv6_zone(host)
    try:
        ipaddress.ip_address(unescaped)
    except ValueError:
        pass
    else:
        return [unescaped]
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    addresses: list[str] = []
    for *_rest, sockaddr in infos:
        addr = str(sockaddr[0])
        if len(sockaddr) >= 4 and sockaddr[3]:
            addr = f"{addr}%{sockaddr[3]}"
        if addr not in addresses:
            addresses.append(addr)
    return addresses or None


_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_USE_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")


def _embedded_ipv4_addresses(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """Return embedded IPv4 address(es) for transition/translation IPv6 prefixes."""
    if ip.ipv4_mapped is not None:
        return [ip.ipv4_mapped]
    if ip.sixtofour is not None:
        return [ip.sixtofour]
    if ip.teredo is not None:
        return [ip.teredo[0], ip.teredo[1]]
    if ip in _NAT64_WELL_KNOWN_NET or ip in _NAT64_LOCAL_USE_NET:
        return [ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)]
    if ip in _SIIT_NET:
        return [ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)]
    if ip in _IPV4_COMPAT_NET and ip not in (
        ipaddress.IPv6Address("::"),
        ipaddress.IPv6Address("::1"),
    ):
        return [ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)]
    return []


def _is_non_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(_unescape_ipv6_zone(address))
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        # CPython marks NAT64 well-known (64:ff9b::/96) as is_reserved=True even
        # when wrapping a public IPv4 target. Judge both NAT64 well-known and
        # IPv4-mapped addresses strictly by their embedded IPv4 address.
        if ip.ipv4_mapped is not None:
            return _is_non_public_address(str(ip.ipv4_mapped))
        if ip in _NAT64_WELL_KNOWN_NET:
            return _is_non_public_address(
                str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
            )
        for embedded in _embedded_ipv4_addresses(ip):
            if _is_non_public_address(str(embedded)):
                return True
    return not ip.is_global or ip.is_multicast or ip.is_reserved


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
        first_timeout: socket.timeout | None = None
        for pinned_ip in self._pinned_ips:
            dial_ip = _unescape_ipv6_zone(pinned_ip)
            try:
                return _conn.connection.create_connection(
                    (dial_ip, self.port),  # type: ignore[arg-type]
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except OSError as exc:
                if isinstance(exc, socket.timeout) and first_timeout is None:
                    first_timeout = exc
                last_exc = exc
        chosen_exc = first_timeout or last_exc
        assert chosen_exc is not None
        if isinstance(chosen_exc, socket.gaierror):
            raise NameResolutionError(self.host, self, chosen_exc) from chosen_exc  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        if isinstance(chosen_exc, socket.timeout):
            raise ConnectTimeoutError(
                self,
                f"Connection to {self.host} timed out.",  # type: ignore[arg-type]
            ) from chosen_exc
        raise NewConnectionError(  # type: ignore[arg-type]
            self,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
            f"Failed to establish a new connection: {chosen_exc}",
        ) from chosen_exc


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
            stream=True,
        )
    finally:
        session.close()


def _read_json_capped(response, max_bytes: int | None = None):
    """Read up to *max_bytes* from *response* and decode JSON, or return None."""
    limit = MAX_CONNECTION_RESPONSE_BYTES if max_bytes is None else max_bytes
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=16384):
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    try:
        return json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
    except ValueError:
        return None


def test_immich_connection(
    server_url: str,
    api_key: str,
    skip_ssl: bool = False,
    timeout: float = 6.0,
    allow_local: bool = False,
) -> ConnectionTestResult:
    """Test connectivity and API key validity against an Immich server.

    Does not leak or log the API key.

    By default, hosts resolving to any non-global or multicast address
    (private, loopback, link-local, CGNAT, reserved, multicast) are rejected
    before any request, and the request is pinned to the validated addresses
    (tried in order) so DNS rebinding between the check and the connection
    cannot redirect it. ``allow_local`` skips the address check for servers
    the user explicitly configured (GUI) or that the e2e harness provisions
    on loopback.

    Environment proxies are ignored for connection tests; custom CA bundles
    configured via ``REQUESTS_CA_BUNDLE`` or ``CURL_CA_BUNDLE`` are still
    honored unless ``skip_ssl`` is true.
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

    verify: bool | str = (
        False
        if skip_ssl
        else (
            os.environ.get("REQUESTS_CA_BUNDLE")
            or os.environ.get("CURL_CA_BUNDLE")
            or True
        )
    )

    try:
        response = _pinned_get(
            requests,
            target_endpoint,
            headers,
            verify=verify,
            timeout=timeout,
            pinned_ips=addresses,
        )
        try:
            status_code = response.status_code
            if 300 <= status_code < 400:
                return ConnectionTestResult(
                    ok=False,
                    message=f"Server returned a redirect (HTTP {status_code}) — connection test aborted.",
                    status_code=status_code,
                )
            if status_code == 200:
                version = None
                data = _read_json_capped(response)
                if isinstance(data, dict):
                    version = data.get("version") or data.get("serverVersion")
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
        finally:
            try:
                response.close()
            except Exception:
                pass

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
    advanced_state: dict | None = None,
) -> ConnectionTestResult:
    """Pre-flight check for server connectivity before execution.

    Only runs if tab_key is in SERVER_REQUIRED_TABS. Callers that expose
    advanced flags should pass *advanced_state* so an enabled
    ``from-skip-ssl=false`` override enforces TLS verification on the
    ``upload-immich`` source check even when global ``skip-ssl`` is enabled.
    """
    from core.cli_schema import SERVER_REQUIRED_TABS

    if tab_key not in SERVER_REQUIRED_TABS:
        return ConnectionTestResult(
            ok=True, message="Serverless command — no server required."
        )

    srv_url = config_state.get("server", "")
    api_key = config_state.get("api_key", "")
    skip_ssl = bool(config_state.get("skip-ssl", False))
    srv_skip_ssl = skip_ssl
    if tab_key == "archive-immich":
        if tab_state and "from-skip-ssl" in tab_state:
            srv_skip_ssl = bool(tab_state.get("from-skip-ssl", skip_ssl))
        if isinstance(advanced_state, dict):
            adv_ssl = advanced_state.get("from-skip-ssl")
            if isinstance(adv_ssl, dict) and adv_ssl.get("enabled"):
                srv_skip_ssl = bool(adv_ssl.get("value", False))

    res = test_immich_connection(
        srv_url, api_key, skip_ssl=srv_skip_ssl, timeout=timeout, allow_local=True
    )
    if not res.ok:
        return res

    if tab_key in ("upload-immich", "archive-immich") and tab_state:
        from_srv = tab_state.get("from-server", "")
        from_key = tab_state.get("from-api-key", "")
        from_ssl = bool(tab_state.get("from-skip-ssl", skip_ssl))
        if isinstance(advanced_state, dict):
            adv_ssl = advanced_state.get("from-skip-ssl")
            if isinstance(adv_ssl, dict) and adv_ssl.get("enabled"):
                from_ssl = bool(adv_ssl.get("value", False))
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
