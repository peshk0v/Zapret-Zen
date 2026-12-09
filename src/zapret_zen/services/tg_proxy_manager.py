from __future__ import annotations

import re
import secrets

from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.settings import SettingsManager
from zapret_zen.services.storage import StorageManager


class TelegramProxyManager:
    """Secret, DC map and link helpers for the Rust ``tg-ws-proxy-rs``.

    Launching the proxy is owned by ``zen-supervisor`` (and by
    ``ProcessManager._start_tg_ws_proxy`` as a thin subprocess adapter); this
    class never starts a Python worker.
    """

    def __init__(
        self,
        storage: StorageManager,
        logging: LoggingManager,
        settings: SettingsManager,
    ) -> None:
        self.storage = storage
        self.logging = logging
        self.settings = settings

    def parse_dc_ip_settings(self, value: str) -> list[str]:
        result: list[str] = []
        for raw in re.split(r"[\n,;]+", str(value or "")):
            item = raw.strip()
            if item:
                result.append(item)
        if not result:
            return ["__empty__"]
        return result

    def ensure_secret(self) -> str:
        settings = self.settings.get()
        secret = (settings.tg_proxy_secret or "").strip().lower()
        if secret.startswith("dd") and len(secret) > 2:
            secret = secret[2:]
        if not secret:
            secret = secrets.token_hex(16)
        if secret != settings.tg_proxy_secret:
            self.settings.update(tg_proxy_secret=secret)
        return secret

    def prompt_proxy_link(self) -> None:
        settings = self.settings.get()
        secret = self.ensure_secret()
        self._ensure_telegram_and_open_proxy_link(
            host=settings.tg_proxy_host,
            port=int(settings.tg_proxy_port),
            secret=secret,
        )

    def _ensure_telegram_and_open_proxy_link(self, *, host: str, port: int, secret: str) -> None:
        import webbrowser

        proxy_url = f"https://t.me/proxy?server={host}&port={port}&secret={secret}"
        webbrowser.open(proxy_url)
