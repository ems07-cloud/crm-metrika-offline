"""Веб-сервис: принимает веб-хуки CRM, копит конверсии и отправляет их в Метрику."""
from __future__ import annotations

import asyncio
import csv
import hmac
import io
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from . import crm, db, metrika
from .config import Settings, load

STATUS_RU = {"new": "в очереди", "sent": "отправлено", "failed": "ошибка", "skipped": "пропущено"}
SOURCE_RU = {"amocrm": "amoCRM", "bitrix24": "Битрикс24"}


def create_app(cfg: Settings | None = None, http: httpx.Client | None = None,
               flush_every: int = 60) -> FastAPI:
    cfg = cfg or load()
    http = http or httpx.Client()
    con = db.connect(cfg.db_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async def loop():
            while True:
                await asyncio.sleep(flush_every)
                await asyncio.to_thread(metrika.flush, con, cfg, http)
        task = asyncio.create_task(loop()) if flush_every > 0 else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="crm-metrika-offline", lifespan=lifespan)
    app.state.con, app.state.cfg = con, cfg

    def store(items: list[dict]) -> dict:
        result = {"new": 0, "skipped": 0, "duplicate": 0}
        for it in items:
            result[db.add(con, **it)] += 1
        return result

    @app.post("/hook/amocrm/{secret}")
    async def hook_amocrm(secret: str, request: Request):
        if not cfg.amo_secret or not hmac.compare_digest(secret, cfg.amo_secret):
            raise HTTPException(403, "неверный адрес веб-хука")
        form = dict(await request.form())
        return store(crm.parse_amocrm(form, cfg))

    @app.post("/hook/bitrix24")
    async def hook_bitrix24(request: Request):
        form = dict(await request.form())
        try:
            items = await asyncio.to_thread(crm.parse_bitrix24, form, cfg, http)
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Битрикс24 не ответил: {e}")   # Битрикс24 повторит веб-хук
        return store(items)

    @app.post("/flush")
    async def flush():
        return await asyncio.to_thread(metrika.flush, con, cfg, http)

    @app.get("/export.csv", response_class=PlainTextResponse)
    def export():
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["source", "deal_id", "target", "client_id", "price", "currency", "datetime", "status", "note"])
        for r in db.latest(con, 100000):
            w.writerow([r["source"], r["deal_id"], r["target"], r["client_id"], r["price"], r["currency"],
                        datetime.fromtimestamp(r["happened_at"]).isoformat(sep=" "), r["status"], r["note"]])
        return buf.getvalue()

    @app.get("/", response_class=HTMLResponse)
    def report():
        return _render(db.stats(con), db.latest(con, 100), cfg)

    return app


def _money(v: float) -> str:
    return f"{v:,.0f}".replace(",", " ") + " ₽"


def _render(st: dict, rows, cfg: Settings) -> str:
    cards = "".join(
        f'<div class="card {k}"><div class="n">{st[k]["n"]}</div><div class="l">{STATUS_RU[k]}</div>'
        f'<div class="s">{_money(st[k]["sum"])}</div></div>' for k in ("sent", "new", "skipped", "failed"))
    body = "".join(
        f'<tr><td>{SOURCE_RU.get(r["source"], r["source"])}</td><td>№ {r["deal_id"]}</td><td><code>{r["target"]}</code></td>'
        f'<td><code>{r["client_id"] or "—"}</code></td><td class="r">{_money(r["price"])}</td>'
        f'<td>{datetime.fromtimestamp(r["happened_at"]).strftime("%d.%m.%Y %H:%M")}</td>'
        f'<td><span class="b {r["status"]}">{STATUS_RU[r["status"]]}</span></td><td class="note">{r["note"]}</td></tr>'
        for r in rows)
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><title>Сделки → Метрика</title>
<style>
body{{font:15px/1.45 "Segoe UI",Arial,sans-serif;margin:0;background:#f4f6f9;color:#1c2430}}
header{{background:#14213d;color:#fff;padding:18px 32px}} header h1{{margin:0;font-size:22px}}
header p{{margin:4px 0 0;color:#b9c4d8}} main{{padding:24px 32px}}
.cards{{display:flex;gap:16px;margin-bottom:22px}} .card{{flex:1;background:#fff;border-radius:10px;padding:16px 20px;border-left:6px solid #999}}
.card .n{{font-size:34px;font-weight:700}} .card .l{{color:#5b6779}} .card .s{{margin-top:4px;font-weight:600}}
.card.sent{{border-color:#1f9d55}} .card.new{{border-color:#2f6fed}} .card.skipped{{border-color:#d99a00}} .card.failed{{border-color:#d64545}}
table{{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden}}
th,td{{padding:10px 14px;text-align:left;border-bottom:1px solid #e8ecf2}} th{{background:#eef1f6;font-weight:600}}
td.r{{text-align:right;white-space:nowrap}} td.note{{color:#8a5a00;font-size:13px}} code{{font-size:13px}}
.b{{padding:3px 10px;border-radius:12px;font-size:13px;color:#fff;white-space:nowrap}}
.b.sent{{background:#1f9d55}} .b.new{{background:#2f6fed}} .b.skipped{{background:#d99a00}} .b.failed{{background:#d64545}}
</style>
<header><h1>Сделки из CRM → офлайн-конверсии Яндекс Метрики</h1>
<p>Счётчик {cfg.counter_id or "—"} · идентификатор посетителя: {cfg.client_id_type}</p></header>
<main><div class="cards">{cards}</div>
<table><tr><th>Откуда</th><th>Сделка</th><th>Цель</th><th>ClientID</th><th>Сумма</th><th>Когда</th><th>Статус</th><th>Примечание</th></tr>
{body}</table></main></html>"""
