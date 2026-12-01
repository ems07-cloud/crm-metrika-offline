"""Демонстрация без аккаунтов: вместо Метрики и Битрикс24 — имитация, сделки вымышленные.
Запуск:  python demo.py   →  отчёт на http://127.0.0.1:8077/"""
import os
import tempfile
import time

import httpx
import uvicorn

from crm2metrika import db
from crm2metrika.app import create_app
from crm2metrika.config import Settings

DEALS = {  # что «вернёт» Битрикс24 на crm.deal.get
    "2041": {"STAGE_ID": "WON", "OPPORTUNITY": "186000", "CURRENCY_ID": "RUB", "UF_CRM_YM_CLIENT_ID": "1764300112458730011"},
    "2044": {"STAGE_ID": "PREPAYMENT_INVOICE", "OPPORTUNITY": "64500", "CURRENCY_ID": "RUB", "UF_CRM_YM_CLIENT_ID": "1764311870093311245"},
    "2047": {"STAGE_ID": "WON", "OPPORTUNITY": "92000", "CURRENCY_ID": "RUB", "UF_CRM_YM_CLIENT_ID": ""},
}
SENT_FILES: list[str] = []


def fake(request: httpx.Request) -> httpx.Response:
    if "offline_conversions/upload" in request.url.path:
        SENT_FILES.append(request.read().decode("utf-8", "replace"))
        return httpx.Response(200, json={"uploading": {"id": 48213 + len(SENT_FILES), "status": "UPLOADED"}})
    deal = dict(DEALS.get(request.url.params.get("id", ""), {}))
    deal["DATE_MODIFY"] = time.strftime("%Y-%m-%dT%H:%M:%S+03:00", time.localtime(time.time() - 5400))
    return httpx.Response(200, json={"result": deal})


def amo(lead_id, status, price, client_id, minutes_ago):
    f = {"leads[status][0][id]": lead_id, "leads[status][0][status_id]": status, "leads[status][0][price]": price,
         "leads[status][0][last_modified]": str(int(time.time()) - minutes_ago * 60)}
    if client_id:
        f["leads[status][0][custom_fields][0][id]"] = "777001"
        f["leads[status][0][custom_fields][0][values][0][value]"] = client_id
    return f


def build():
    path = os.path.join(tempfile.mkdtemp(), "demo.sqlite3")
    cfg = Settings(counter_id="12345678", token="demo", db_path=path, amo_secret="demo", amo_client_id_field="777001",
                   amo_stages={"142": "deal_won", "61500": "invoice_sent"},
                   b24_webhook_url="https://b24.example/rest/1/key",
                   b24_stages={"WON": "deal_won", "PREPAYMENT_INVOICE": "invoice_sent"})
    app = create_app(cfg, httpx.Client(transport=httpx.MockTransport(fake)), flush_every=0)
    from fastapi.testclient import TestClient
    c = TestClient(app)
    for form in (amo("30511", "61500", "48000", "1764120045118822907", 600),
                 amo("30511", "142", "48000", "1764120045118822907", 420),
                 amo("30518", "142", "125000", "1764188710254400318", 300),
                 amo("30520", "142", "17500", "", 240)):
        c.post("/hook/amocrm/demo", data=form)
    for deal_id in ("2041", "2044"):
        c.post("/hook/bitrix24", data={"event": "ONCRMDEALUPDATE", "data[FIELDS][ID]": deal_id})
    c.post("/flush")
    c.post("/hook/bitrix24", data={"event": "ONCRMDEALUPDATE", "data[FIELDS][ID]": "2047"})
    c.post("/hook/amocrm/demo", data=amo("30527", "142", "39900", "1764402233019945120", 12))
    c.post("/hook/amocrm/demo", data=amo("30529", "61500", "210000", "1764415590771203366", 4))
    return app


if __name__ == "__main__":
    uvicorn.run(build(), host="127.0.0.1", port=8077, log_level="warning")
