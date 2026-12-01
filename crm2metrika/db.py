"""Очередь конверсий в SQLite. Одна сделка + одна цель = одна строка: повторный веб-хук дубля не создаёт."""
from __future__ import annotations

import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,            -- amocrm | bitrix24
    deal_id TEXT NOT NULL,
    target TEXT NOT NULL,            -- идентификатор цели в Метрике
    client_id TEXT NOT NULL DEFAULT '',
    price REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'RUB',
    happened_at INTEGER NOT NULL,    -- время события, unix
    status TEXT NOT NULL,            -- new | sent | failed | skipped
    attempts INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',   -- причина пропуска или текст ошибки
    upload_id TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    UNIQUE (source, deal_id, target)
);
"""


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def add(con, *, source, deal_id, target, client_id, price, currency, happened_at) -> str:
    """Кладёт конверсию в очередь. Возвращает new, skipped (нет ClientID) или duplicate."""
    status, note = ("new", "") if client_id else ("skipped", "в сделке нет ClientID Метрики")
    try:
        with con:
            con.execute(
                "INSERT INTO conversions (source, deal_id, target, client_id, price, currency,"
                " happened_at, status, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (source, str(deal_id), target, client_id or "", float(price or 0), currency or "RUB",
                 int(happened_at), status, note, int(time.time())))
    except sqlite3.IntegrityError:
        return "duplicate"
    return status


def pending(con, max_attempts: int) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM conversions WHERE status='new' AND attempts < ? ORDER BY id",
                       (max_attempts,)).fetchall()


def mark_sent(con, ids, upload_id: str) -> None:
    with con:
        con.executemany("UPDATE conversions SET status='sent', upload_id=?, note='', attempts=attempts+1"
                        " WHERE id=?", [(upload_id, i) for i in ids])


def mark_error(con, ids, error: str, max_attempts: int) -> None:
    with con:
        con.executemany(
            "UPDATE conversions SET attempts=attempts+1, note=?,"
            " status=CASE WHEN attempts+1 >= ? THEN 'failed' ELSE 'new' END WHERE id=?",
            [(error[:300], max_attempts, i) for i in ids])


def stats(con) -> dict:
    rows = con.execute("SELECT status, COUNT(*) n, COALESCE(SUM(price),0) s FROM conversions GROUP BY status")
    out = {k: {"n": 0, "sum": 0.0} for k in ("new", "sent", "failed", "skipped")}
    for r in rows:
        out[r["status"]] = {"n": r["n"], "sum": r["s"]}
    return out


def latest(con, limit: int = 100) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM conversions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
