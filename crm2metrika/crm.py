"""Разбор веб-хуков CRM. На выходе — одинаковый словарь для обеих систем."""
from __future__ import annotations

import re
import time
from datetime import datetime

import httpx

from .config import Settings

_AMO_KEY = re.compile(r"^leads\[(status|update|add)\]\[(\d+)\]\[(.+)\]$")
_AMO_FIELD_ID = re.compile(r"^custom_fields\]\[(\d+)\]\[id$")


def parse_amocrm(form: dict[str, str], cfg: Settings) -> list[dict]:
    """amoCRM шлёт форму вида leads[status][0][id]=..., leads[status][0][status_id]=...,
    leads[status][0][custom_fields][1][id]=..., ...[values][0][value]=...
    Собираем сделки и оставляем те, чей статус привязан к цели."""
    leads: dict[tuple[str, str], dict[str, str]] = {}
    for key, value in form.items():
        m = _AMO_KEY.match(key)
        if m:
            leads.setdefault((m.group(1), m.group(2)), {})[m.group(3)] = value
    out = []
    for lead in leads.values():
        target = cfg.amo_stages.get(str(lead.get("status_id", "")))
        if not target or not lead.get("id"):
            continue
        client_id = ""
        for k, v in lead.items():
            m = _AMO_FIELD_ID.match(k)
            if m and str(v) == cfg.amo_client_id_field:
                client_id = lead.get(f"custom_fields][{m.group(1)}][values][0][value", "")
        out.append({
            "source": "amocrm", "deal_id": lead["id"], "target": target,
            "client_id": client_id.strip(), "price": _num(lead.get("price")), "currency": "RUB",
            "happened_at": int(_num(lead.get("last_modified") or lead.get("updated_at")) or time.time()),
        })
    return out


def parse_bitrix24(form: dict[str, str], cfg: Settings, http: httpx.Client) -> list[dict]:
    """Исходящий веб-хук Битрикс24 присылает только номер сделки (data[FIELDS][ID]).
    Остальное дочитываем методом crm.deal.get через входящий веб-хук."""
    if cfg.b24_app_token and form.get("auth[application_token]") != cfg.b24_app_token:
        raise PermissionError("неверный токен приложения Битрикс24")
    deal_id = form.get("data[FIELDS][ID]")
    if not deal_id or not form.get("event", "").upper().startswith("ONCRMDEAL"):
        return []
    r = http.get(f"{cfg.b24_webhook_url}/crm.deal.get", params={"id": deal_id}, timeout=15)
    r.raise_for_status()
    deal = r.json().get("result") or {}
    target = cfg.b24_stages.get(str(deal.get("STAGE_ID", "")))
    if not target:
        return []
    return [{
        "source": "bitrix24", "deal_id": str(deal_id), "target": target,
        "client_id": str(deal.get(cfg.b24_client_id_field) or "").strip(),
        "price": _num(deal.get("OPPORTUNITY")), "currency": deal.get("CURRENCY_ID") or "RUB",
        "happened_at": _iso(deal.get("DATE_MODIFY")),
    }]


def _num(v) -> float:
    try:
        return float(str(v).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return 0.0


def _iso(v) -> int:
    try:
        return int(datetime.fromisoformat(str(v)).timestamp())
    except (TypeError, ValueError):
        return int(time.time())
