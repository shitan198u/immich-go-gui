"""Network awareness for the Monitor subsystem.

Detects metered connections, Wi-Fi SSID, and enforces upload policies
(e.g., pause on metered, only upload on specific SSIDs).
"""

import logging
import os
import re
import subprocess
import sys
import threading
from enum import Enum
from urllib.parse import urlsplit

from .appimage_detect import restore_appimage_ld_library_path
from .binary_manager import scrub_sensitive_env
from .monitor_config import NetworkPolicy

_log = logging.getLogger(__name__)


class NetworkStatus(str, Enum):
    """Current network state."""

    UNKNOWN = "unknown"
    ALLOWED = "allowed"  # Policy permits uploads
    BLOCKED_METERED = "blocked_metered"  # On a metered connection
    BLOCKED_SSID = "blocked_ssid"  # Not on an allowed SSID
    BLOCKED_OFFLINE = "blocked_offline"  # No network connection


class NetworkMonitor:
    """Checks network conditions against the configured policy."""

    def __init__(
        self,
        policy: NetworkPolicy,
        allowed_ssids: list[str] | None = None,
        server_url: str = "",
    ):
        self._lock = threading.Lock()
        self._policy = policy
        self._allowed_ssids = set(allowed_ssids or [])
        self._server_url = (server_url or "").strip()
        self._generation = 0

    @property
    def generation(self) -> int:
        """Monotonic counter bumped whenever policy, SSIDs, or server URL change."""
        with self._lock:
            return self._generation

    def set_server_url(self, server_url: str) -> None:
        """Update the target server URL used for reachability checks."""
        with self._lock:
            cleaned = (server_url or "").strip()
            if cleaned != self._server_url:
                self._server_url = cleaned
                self._generation += 1

    def update_policy(
        self,
        policy: NetworkPolicy,
        allowed_ssids: list[str] | None = None,
        server_url: str | None = None,
    ) -> int:
        """Atomically update network policy, allowed SSIDs, and optionally server URL."""
        with self._lock:
            new_ssids = set(allowed_ssids or [])
            new_server = (
                self._server_url if server_url is None else (server_url or "").strip()
            )
            if (
                policy != self._policy
                or new_ssids != self._allowed_ssids
                or new_server != self._server_url
            ):
                self._policy = policy
                self._allowed_ssids = new_ssids
                self._server_url = new_server
                self._generation += 1
            return self._generation

    def check_status(self) -> NetworkStatus:
        """Check current network state against policy.

        Returns:
            NetworkStatus indicating if uploads should be allowed.
        """
        with self._lock:
            policy = self._policy
            allowed_ssids = frozenset(self._allowed_ssids)
            server_url = self._server_url

        # Check if online (prefer configured Immich server so LAN-only setups work)
        online = (
            self._is_server_reachable(server_url) if server_url else self._is_online()
        )
        if not online:
            return NetworkStatus.BLOCKED_OFFLINE

        if policy == NetworkPolicy.ALWAYS:
            return NetworkStatus.ALLOWED

        # Check metered
        if policy == NetworkPolicy.NO_METERED:
            if self._is_metered():
                return NetworkStatus.BLOCKED_METERED
            return NetworkStatus.ALLOWED

        # Check SSID
        if policy == NetworkPolicy.SSID_ONLY:
            current_ssid = self._get_ssid()
            if not current_ssid:
                return NetworkStatus.UNKNOWN
            if current_ssid not in allowed_ssids:
                return NetworkStatus.BLOCKED_SSID
            return NetworkStatus.ALLOWED

        return NetworkStatus.UNKNOWN

    @staticmethod
    def _is_online() -> bool:
        """Basic internet connectivity test."""
        import socket

        try:
            with socket.create_connection(("8.8.8.8", 53), timeout=3):
                return True
        except OSError:
            return False

    @staticmethod
    def _is_server_reachable(server_url: str) -> bool:
        """Check TCP reachability of the configured Immich server (supports LAN-only setups)."""
        import socket

        try:
            parts = urlsplit(
                server_url if "://" in server_url else f"http://{server_url}"
            )
            host = parts.hostname
            if not host:
                return NetworkMonitor._is_online()
            port = parts.port or (443 if parts.scheme == "https" else 80)
            with socket.create_connection((host, port), timeout=3):
                return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def _is_metered() -> bool:
        """Check if the current network is metered.

        No reliable detection is available yet: the correct Windows
        implementation requires the INetworkConnectionCost COM API and is
        tracked as a follow-up.  Returning False avoids permanently
        blocking uploads on a false positive.
        """
        return False

    @staticmethod
    def _get_ssid() -> str | None:
        """Get the current Wi-Fi SSID name."""
        if sys.platform.startswith("win"):
            return _get_ssid_windows()
        if sys.platform == "darwin":
            return _get_ssid_macos()
        return _get_ssid_linux()


def _get_ssid_macos() -> str | None:
    """Get Wi-Fi SSID on macOS via airport framework or networksetup."""
    airport_bin = "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport"
    if os.path.exists(airport_bin):
        try:
            result = subprocess.run(
                [airport_bin, "-I"],
                env=restore_appimage_ld_library_path(scrub_sensitive_env()),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for line in result.stdout.splitlines():
                line = line.strip()
                if line.startswith(("SSID:", "SSID :")):
                    ssid = line.split(":", 1)[1].strip()
                    if ssid:
                        return ssid
        except Exception:
            pass

    try:
        result = subprocess.run(
            ["networksetup", "-getairportnetwork", "en0"],
            env=restore_appimage_ld_library_path(scrub_sensitive_env()),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if "Current Wi-Fi Network:" in result.stdout:
            ssid = result.stdout.split("Current Wi-Fi Network:", 1)[1].strip()
            if ssid and ssid != "<redacted>":
                return ssid
    except Exception:
        pass

    try:
        result = subprocess.run(
            ["ipconfig", "getsummary", "en0"],
            env=restore_appimage_ld_library_path(scrub_sensitive_env()),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("SSID") and ":" in line:
                ssid = line.split(":", 1)[1].strip()
                if ssid and ssid != "<redacted>":
                    return ssid
    except Exception:
        pass

    return None


def _get_ssid_windows() -> str | None:
    """Get Wi-Fi SSID on Windows using netsh."""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            env=restore_appimage_ld_library_path(scrub_sensitive_env()),
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            check=False,
        )
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("SSID") and ":" in line:
                ssid = line.split(":", 1)[1].strip()
                if ssid:
                    return ssid
    except Exception:
        pass
    return None


def _get_ssid_linux() -> str | None:
    """Get Wi-Fi SSID on Linux via nmcli or iwconfig."""
    # Try nmcli first
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"],
            env=restore_appimage_ld_library_path(scrub_sensitive_env()),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        for line in result.stdout.splitlines():
            if line.startswith("yes:"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass

    # Try iwconfig as fallback
    try:
        result = subprocess.run(
            ["iwconfig"],
            env=restore_appimage_ld_library_path(scrub_sensitive_env()),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        for line in result.stdout.splitlines():
            if 'ESSID:"' in line:
                match = re.search(
                    r'ESSID:"(.*?)"(?=(?:\s+\[\d+\])?(?:\s+Nickname:"|\s*$))',
                    line,
                )
                ssid = match.group(1) if match else None
                if ssid and ssid != "off/any":
                    return ssid
    except Exception:
        pass

    return None
