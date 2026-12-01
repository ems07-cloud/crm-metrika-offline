"""Настройки: один файл config.toml, секреты можно переопределить переменными окружения."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    counter_id: str = ""
    token: str = ""
    client_id_type: str = "CLIENT_ID"          # CLIENT_ID | USER_ID | YCLID
    api_base: str = "https://api-metrika.yandex.net"
    db_path: str = "conversions.sqlite3"
    max_attempts: int = 5
    # amoCRM
    amo_secret: str = ""                        # часть адреса веб-хука: /hook/amocrm/<secret>
    amo_client_id_field: str = ""               # id поля сделки, где лежит ClientID Метрики
    amo_stages: dict[str, str] = field(default_factory=dict)   # id статуса -> идентификатор цели
    # Битрикс24
    b24_webhook_url: str = ""                   # входящий веб-хук для crm.deal.get
    b24_app_token: str = ""                     # токен исходящего веб-хука (проверка отправителя)
    b24_client_id_field: str = "UF_CRM_YM_CLIENT_ID"
    b24_stages: dict[str, str] = field(default_factory=dict)   # STAGE_ID -> идентификатор цели


def load(path: str | os.PathLike = "config.toml") -> Settings:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else {}
    m, a, b = raw.get("metrika", {}), raw.get("amocrm", {}), raw.get("bitrix24", {})
    return Settings(
        counter_id=str(m.get("counter_id", "")),
        token=os.getenv("METRIKA_TOKEN", m.get("token", "")),
        client_id_type=m.get("client_id_type", "CLIENT_ID"),
        api_base=m.get("api_base", "https://api-metrika.yandex.net"),
        db_path=raw.get("db_path", "conversions.sqlite3"),
        max_attempts=int(raw.get("max_attempts", 5)),
        amo_secret=os.getenv("AMO_SECRET", a.get("secret", "")),
        amo_client_id_field=str(a.get("client_id_field_id", "")),
        amo_stages={str(k): v for k, v in a.get("stages", {}).items()},
        b24_webhook_url=os.getenv("B24_WEBHOOK_URL", b.get("webhook_url", "")).rstrip("/"),
        b24_app_token=os.getenv("B24_APP_TOKEN", b.get("app_token", "")),
        b24_client_id_field=b.get("client_id_field", "UF_CRM_YM_CLIENT_ID"),
        b24_stages={str(k): v for k, v in b.get("stages", {}).items()},
    )
