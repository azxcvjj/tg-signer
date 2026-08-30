"""Explicit proxy routing; never print credentials in diagnostics."""

import os
from urllib.parse import quote, unquote, urlparse

_preferred_telegram_proxy: str | None = None


def validate_proxy(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value or value == "direct":
        return None
    try:
        parsed = urlparse(value)
        valid = (
            parsed.scheme in {"http", "https", "socks5", "socks5h", "socks4"}
            and parsed.hostname
            and parsed.port
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("代理地址必须包含支持的协议、主机和端口")
    return value


def proxy_dict(value: str | None) -> dict | None:
    value = validate_proxy(value)
    if not value:
        return None
    parsed = urlparse(value)
    return {
        "scheme": "socks5" if parsed.scheme == "socks5h" else parsed.scheme,
        "hostname": parsed.hostname,
        "port": parsed.port,
        "username": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
    }


def proxy_url(proxy: dict | None) -> str | None:
    if not proxy:
        return None
    host = proxy["hostname"]
    if ":" in host:
        host = f"[{host}]"
    credentials = ""
    if proxy.get("username"):
        credentials = quote(proxy["username"], safe="")
        if proxy.get("password"):
            credentials += ":" + quote(proxy["password"], safe="")
        credentials += "@"
    return f"{proxy['scheme']}://{credentials}{host}:{proxy['port']}"


def telegram_proxies(primary: str | None = None) -> list[str | None]:
    primary = validate_proxy(primary or os.environ.get("TG_PROXY"))
    fallback = validate_proxy(os.environ.get("TG_PROXY_FALLBACK"))
    return list(dict.fromkeys([primary] + ([fallback] if fallback else [])))


def prefer_telegram_proxy(value: str | None) -> None:
    global _preferred_telegram_proxy
    _preferred_telegram_proxy = value


def http_proxy_routes(setting: str | None) -> list[str | None]:
    if setting == "telegram":
        routes = telegram_proxies()
        if _preferred_telegram_proxy in routes:
            routes.remove(_preferred_telegram_proxy)
            routes.insert(0, _preferred_telegram_proxy)
        return routes
    return [validate_proxy(setting)]


def proxy_label(value: str | None) -> str:
    if not value:
        return "直连"
    parsed = urlparse(value)
    return f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
