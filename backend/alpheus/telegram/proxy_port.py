"""Find the current port of a local proxy whose port changes on every start.

Some proxy apps start their core on a new local port each time, so a fixed
``ALPHEUS_TELEGRAM_PROXY`` stops working after such an app restarts. With
``ALPHEUS_TELEGRAM_PROXY_PROCESS`` set, the port in the proxy URL is replaced by the port the
named process listens on at the proxy's host, every time a Telegram client is created.

With ``ALPHEUS_TELEGRAM_PROXY=system`` the Windows system proxy is read instead, also before
each connection. VPN apps set it when they are switched on, so
Alpheus follows whichever of them is on.
"""

from __future__ import annotations

import logging
import sys
import urllib.request
from urllib.parse import urlsplit, urlunsplit

import psutil

from alpheus import config
from alpheus.exceptions import ConfigError

logger = logging.getLogger(__name__)

# Listening addresses that also accept connections to a loopback proxy host.
_ANY_ADDRESSES = {"0.0.0.0", "::"}


def listening_ports(process_name: str, host: str) -> list[int]:
    """List the TCP ports that processes with this name listen on at the host.

    :param process_name: Start of the process name without regard to case, e.g. ``xray``.
    :param host: Address the proxy is reached at, e.g. ``127.0.0.1``.
    :return: Sorted distinct ports; empty when no such process listens there.
    """
    wanted = process_name.lower()
    ports: set[int] = set()
    for process in psutil.process_iter(["name"]):
        if not (process.info["name"] or "").lower().startswith(wanted):
            continue
        try:
            # psutil 6 renamed connections() to net_connections().
            read = getattr(process, "net_connections", None) or process.connections
            connections = read(kind="tcp")
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
        for connection in connections:
            address = connection.laddr
            if connection.status == psutil.CONN_LISTEN and (
                address.ip == host or address.ip in _ANY_ADDRESSES
            ):
                ports.add(address.port)
    return sorted(ports)


def current_proxy(proxy_url: str | None, process_name: str | None) -> str | None:
    """Return the proxy URL to use now, with the proxy process's current port if one is set.

    Telegram and the site feeds use it. The proxy app may take a new port each time
    it starts, so the port is looked up before each connection.

    :param proxy_url: Proxy URL from the settings, ``config.TELEGRAM_PROXY_SYSTEM`` for the
        system proxy, or ``None`` for a direct connection.
    :param process_name: Start of the proxy process name, or ``None`` to keep the URL's port.
        Ignored for the system proxy.
    :return: The proxy URL, or ``None`` for a direct connection.
    :raises ConfigError: If the process is set but does not listen on the proxy host.
    """
    if not proxy_url:
        return None
    if proxy_url == config.TELEGRAM_PROXY_SYSTEM:
        return system_proxy()
    if not process_name:
        return proxy_url
    return proxy_with_current_port(proxy_url, process_name)


def system_proxy() -> str | None:
    """Read the Windows system proxy as it is now.

    :return: Proxy URL such as ``http://127.0.0.1:52087``, or ``None`` when the system proxy
        is off or the system is not Windows; the connection is direct then.
    """
    if sys.platform != "win32":
        return None
    # Reads ProxyEnable and ProxyServer of the current user's Internet Settings; an empty
    # result means the system proxy is switched off.
    proxies = urllib.request.getproxies_registry()
    url = proxies.get("https") or proxies.get("http")
    if url is None:
        logger.warning("The system proxy is off; connecting directly")
    return url


def proxy_with_current_port(proxy_url: str, process_name: str) -> str:
    """Put the port the proxy process listens on now into a proxy URL.

    :param proxy_url: Proxy URL; its port is replaced (it may be left out).
    :param process_name: Start of the proxy process name, e.g. ``xray``.
    :return: The proxy URL with the current port.
    :raises ConfigError: If the URL has no host, or no such process listens on that host.
    """
    parts = urlsplit(proxy_url)
    host = parts.hostname
    if not host:
        raise ConfigError("The Telegram proxy URL has no host")
    ports = listening_ports(process_name, host)
    if not ports:
        raise ConfigError(
            f"No process named {process_name}* listens on {host}; is the proxy app running?"
        )
    if len(ports) > 1:
        logger.warning(
            "%s* listens on several ports %s; the lowest one is used", process_name, ports
        )
    credentials = parts.netloc.rpartition("@")[0]
    netloc = f"{credentials}@" if credentials else ""
    netloc += f"[{host}]" if ":" in host else host
    return urlunsplit(parts._replace(netloc=f"{netloc}:{ports[0]}"))
