from __future__ import annotations

from contextlib import ExitStack
from ipaddress import IPv6Address, ip_address
from urllib.request import getproxies

import httpx

from didwhat.report_models import ReportError


def _bypass_pattern(host: str) -> str:
    if "://" in host:
        return host
    if host.startswith("["):
        end = host.index("]")
        IPv6Address(host[1:end])
        if host[end + 1:] and not host[end + 1:].startswith(":"):
            raise ValueError("Invalid bracketed IPv6 host.")
        return "all://" + host
    try:
        address = ip_address(host.split("/")[0])
    except ValueError:
        return "all://" + (host if host.lower() == "localhost" else "*" + host)
    return "all://" + (f"[{host}]" if address.version == 6 else host)


def environment_proxy_map() -> dict[str, httpx.Proxy | None]:
    """Keep HTTPX routing semantics, accepting bracketed IPv6 bypass hosts too."""
    # The public stdlib resolver preserves environment precedence and Windows/macOS
    # system proxy discovery. Never rewrite os.environ in a shared worker process.
    info = getproxies()
    bypasses = [host.strip() for host in info.get("no", "").split(",")]
    if "*" in bypasses:
        return {}

    proxies: dict[str, httpx.Proxy | None] = {}
    for scheme in ("http", "https", "all"):
        value = info.get(scheme)
        if not value:
            continue
        try:
            proxy = httpx.Proxy(value if "://" in value else "http://" + value)
            if not proxy.url.host or proxy.url.port is not None and not 1 <= proxy.url.port <= 65535:
                raise ValueError("Invalid proxy host or port.")
        except (httpx.InvalidURL, ValueError):
            raise ReportError("provider_proxy_configuration",
                f"Invalid {scheme.upper()}_PROXY or system proxy URL/port. Correct this worker's proxy settings, then restart it and retry.") from None
        proxies[scheme + "://"] = proxy

    for index, host in enumerate(bypasses, 1):
        if not host:
            continue
        try:
            pattern = _bypass_pattern(host)
            httpx.URL(pattern)
        except (httpx.InvalidURL, ValueError):
            raise ReportError("provider_proxy_configuration",
                f"Invalid NO_PROXY entry #{index}. Use a hostname, IPv6 address or URL with a valid port; correct this worker's settings, then restart it and retry.") from None
        proxies[pattern] = None
    return proxies


def provider_client(timeout: httpx.Timeout, transport=None) -> httpx.Client:
    """Own a client-local proxy map while retaining environment CA configuration."""
    if transport is not None:
        # Supplied transports already bypass HTTPX environment proxies. Preserve
        # that contract for tests and callers providing their own request routing.
        return httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)

    proxy_map = environment_proxy_map()
    with ExitStack() as cleanup:
        direct = httpx.HTTPTransport(trust_env=True)
        cleanup.callback(direct.close)
        mounts = {}
        for pattern, proxy in proxy_map.items():
            if proxy is None:
                mounts[pattern] = None
            else:
                mounted = httpx.HTTPTransport(proxy=proxy, trust_env=True)
                cleanup.callback(mounted.close)
                mounts[pattern] = mounted
        # An explicit direct transport prevents HTTPX reparsing the unnormalized
        # environment proxy list; trust_env still loads SSL_CERT_FILE/SSL_CERT_DIR.
        client = httpx.Client(timeout=timeout, follow_redirects=False,
            trust_env=True, transport=direct, mounts=mounts)
        cleanup.pop_all()  # The client now owns all transports, including closing them.
        return client
