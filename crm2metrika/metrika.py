"""Отправка офлайн-конверсий в Яндекс Метрику одним CSV-файлом."""
from __future__ import annotations

import csv
import io

import httpx

from . import db
from .config import Settings

_ID_COLUMN = {"CLIENT_ID": "ClientId", "USER_ID": "UserId", "YCLID": "Yclid"}


def build_csv(rows, client_id_type: str = "CLIENT_ID") -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([_ID_COLUMN[client_id_type], "Target", "DateTime", "Price", "Currency"])
    for r in rows:
        w.writerow([r["client_id"], r["target"], r["happened_at"], f"{r['price']:.2f}", r["currency"]])
    return buf.getvalue()


def flush(con, cfg: Settings, http: httpx.Client) -> dict:
    """Отправляет всё, что накопилось. Сбой Метрики конверсии не теряет: они остаются в очереди
    и уйдут следующим заходом; после max_attempts неудач строка помечается failed."""
    rows = db.pending(con, cfg.max_attempts)
    if not rows:
        return {"sent": 0, "error": ""}
    ids = [r["id"] for r in rows]
    url = f"{cfg.api_base}/management/v1/counter/{cfg.counter_id}/offline_conversions/upload"
    try:
        resp = http.post(url, headers={"Authorization": f"OAuth {cfg.token}"},
                         files={"file": ("conversions.csv", build_csv(rows, cfg.client_id_type), "text/csv")},
                         timeout=30)
        if resp.status_code >= 400:
            raise RuntimeError(f"Метрика ответила {resp.status_code}: {resp.text[:200]}")
        upload_id = str((resp.json().get("uploading") or {}).get("id", ""))
    except (httpx.HTTPError, RuntimeError, ValueError) as e:
        db.mark_error(con, ids, str(e), cfg.max_attempts)
        return {"sent": 0, "error": str(e)}
    db.mark_sent(con, ids, upload_id)
    return {"sent": len(ids), "error": "", "upload_id": upload_id}
