"""Проверки без живых аккаунтов: Метрика и Битрикс24 заменены имитацией по форматам документации."""
import httpx
import pytest
from fastapi.testclient import TestClient

from crm2metrika import crm, db, metrika
from crm2metrika.app import create_app
from crm2metrika.config import Settings


def make_cfg(tmp_path, **kw) -> Settings:
    base = dict(counter_id="12345678", token="t", db_path=str(tmp_path / "q.sqlite3"),
                amo_secret="s3cret", amo_client_id_field="777001", amo_stages={"142": "deal_won"},
                b24_webhook_url="https://b24.example/rest/1/key", b24_app_token="apptoken",
                b24_stages={"WON": "deal_won", "PREPAYMENT_INVOICE": "invoice_sent"}, max_attempts=3)
    base.update(kw)
    return Settings(**base)


class Fake:
    """Имитация двух внешних сервисов: запоминает запросы и отвечает как настоящие."""

    def __init__(self, metrika_status=200, deal=None):
        self.metrika_status, self.deal, self.uploads = metrika_status, deal or {}, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if "offline_conversions/upload" in request.url.path:
            self.uploads.append(request)
            if self.metrika_status != 200:
                return httpx.Response(self.metrika_status, text="Service Unavailable")
            return httpx.Response(200, json={"uploading": {"id": 9001, "status": "UPLOADED"}})
        if request.url.path.endswith("/crm.deal.get"):
            return httpx.Response(200, json={"result": self.deal})
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def amo_form(lead_id="501", status="142", price="45000", client_id="1700000000123456789"):
    f = {"leads[status][0][id]": lead_id, "leads[status][0][status_id]": status,
         "leads[status][0][price]": price, "leads[status][0][last_modified]": "1796100000",
         "leads[status][0][custom_fields][0][id]": "555", "leads[status][0][custom_fields][0][values][0][value]": "x"}
    if client_id:
        f["leads[status][0][custom_fields][1][id]"] = "777001"
        f["leads[status][0][custom_fields][1][values][0][value]"] = client_id
    return f


B24_FORM = {"event": "ONCRMDEALUPDATE", "data[FIELDS][ID]": "88", "auth[application_token]": "apptoken"}
B24_DEAL = {"ID": "88", "STAGE_ID": "WON", "OPPORTUNITY": "120000.00", "CURRENCY_ID": "RUB",
            "DATE_MODIFY": "2026-11-30T14:05:00+03:00", "UF_CRM_YM_CLIENT_ID": "1699999999000111222"}


@pytest.fixture
def env(tmp_path):
    fake = Fake(deal=dict(B24_DEAL))
    cfg = make_cfg(tmp_path)
    app = create_app(cfg, fake.client(), flush_every=0)
    return TestClient(app), fake, cfg, app.state.con


def test_amocrm_parse_takes_client_id_from_the_right_field(tmp_path):
    items = crm.parse_amocrm(amo_form(), make_cfg(tmp_path))
    assert items == [{"source": "amocrm", "deal_id": "501", "target": "deal_won",
                      "client_id": "1700000000123456789", "price": 45000.0, "currency": "RUB",
                      "happened_at": 1796100000}]


def test_amocrm_status_without_goal_is_ignored(tmp_path):
    assert crm.parse_amocrm(amo_form(status="999"), make_cfg(tmp_path)) == []


def test_amocrm_hook_queues_conversion(env):
    client, _, _, con = env
    assert client.post("/hook/amocrm/s3cret", data=amo_form()).json() == {"new": 1, "skipped": 0, "duplicate": 0}
    assert db.stats(con)["new"]["n"] == 1


def test_amocrm_wrong_secret_is_rejected(env):
    client, _, _, con = env
    assert client.post("/hook/amocrm/guess", data=amo_form()).status_code == 403
    assert db.latest(con) == []


def test_repeated_webhook_does_not_create_duplicate(env):
    client, _, _, con = env
    client.post("/hook/amocrm/s3cret", data=amo_form())
    assert client.post("/hook/amocrm/s3cret", data=amo_form()).json()["duplicate"] == 1
    assert len(db.latest(con)) == 1


def test_deal_without_client_id_is_skipped_with_reason(env):
    client, fake, _, con = env
    client.post("/hook/amocrm/s3cret", data=amo_form(client_id=""))
    row = db.latest(con)[0]
    assert (row["status"], row["note"]) == ("skipped", "в сделке нет ClientID Метрики")
    client.post("/flush")
    assert fake.uploads == []          # в Метрику пустой идентификатор не уходит


def test_bitrix24_hook_reads_deal_and_queues(env):
    client, _, _, con = env
    assert client.post("/hook/bitrix24", data=B24_FORM).json()["new"] == 1
    row = db.latest(con)[0]
    assert (row["source"], row["deal_id"], row["target"], row["price"]) == ("bitrix24", "88", "deal_won", 120000.0)
    assert row["client_id"] == "1699999999000111222"


def test_bitrix24_wrong_app_token_is_rejected(env):
    client, _, _, _ = env
    assert client.post("/hook/bitrix24", data={**B24_FORM, "auth[application_token]": "bad"}).status_code == 403


def test_bitrix24_stage_without_goal_is_ignored(env):
    client, fake, _, con = env
    fake.deal["STAGE_ID"] = "NEW"
    assert client.post("/hook/bitrix24", data=B24_FORM).json() == {"new": 0, "skipped": 0, "duplicate": 0}


def test_same_deal_on_two_stages_gives_two_goals(env):
    client, fake, _, con = env
    fake.deal["STAGE_ID"] = "PREPAYMENT_INVOICE"
    client.post("/hook/bitrix24", data=B24_FORM)
    fake.deal["STAGE_ID"] = "WON"
    client.post("/hook/bitrix24", data=B24_FORM)
    assert sorted(r["target"] for r in db.latest(con)) == ["deal_won", "invoice_sent"]


def test_csv_has_header_and_rows_in_metrika_format():
    rows = [{"client_id": "111", "target": "deal_won", "happened_at": 1796100000, "price": 45000.0, "currency": "RUB"}]
    assert metrika.build_csv(rows) == "ClientId,Target,DateTime,Price,Currency\n111,deal_won,1796100000,45000.00,RUB\n"
    assert metrika.build_csv(rows, "YCLID").startswith("Yclid,")


def test_flush_uploads_one_file_and_marks_sent(env):
    client, fake, cfg, con = env
    client.post("/hook/amocrm/s3cret", data=amo_form())
    client.post("/hook/bitrix24", data=B24_FORM)
    assert client.post("/flush").json() == {"sent": 2, "error": "", "upload_id": "9001"}
    req = fake.uploads[0]
    assert req.url.path == "/management/v1/counter/12345678/offline_conversions/upload"
    assert req.headers["authorization"] == "OAuth t"
    assert b"1700000000123456789,deal_won,1796100000,45000.00,RUB" in req.read()
    assert {r["status"] for r in db.latest(con)} == {"sent"}
    assert client.post("/flush").json()["sent"] == 0      # второй раз то же самое не отправляется
    assert len(fake.uploads) == 1


def test_metrika_failure_keeps_conversion_then_gives_up(env):
    client, fake, cfg, con = env
    fake.metrika_status = 503
    client.post("/hook/amocrm/s3cret", data=amo_form())
    assert "503" in client.post("/flush").json()["error"]
    row = db.latest(con)[0]
    assert (row["status"], row["attempts"]) == ("new", 1)   # осталась в очереди
    client.post("/flush"), client.post("/flush")
    assert db.latest(con)[0]["status"] == "failed"          # после трёх неудач — ошибка, видна в отчёте


def test_conversion_goes_out_after_metrika_recovers(env):
    client, fake, _, con = env
    fake.metrika_status = 503
    client.post("/hook/amocrm/s3cret", data=amo_form())
    client.post("/flush")
    fake.metrika_status = 200
    assert client.post("/flush").json()["sent"] == 1
    assert db.latest(con)[0]["status"] == "sent"


def test_report_page_and_export(env):
    client, _, _, _ = env
    client.post("/hook/amocrm/s3cret", data=amo_form())
    client.post("/flush")
    page = client.get("/").text
    assert "отправлено" in page and "№ 501" in page and "45 000 ₽" in page
    assert "amocrm,501,deal_won" in client.get("/export.csv").text
