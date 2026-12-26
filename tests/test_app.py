"""Локальные проверки без сетевых обращений. Запуск python -m pytest -q."""
import copy
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import common
import services
import web
import worker
from document import render_pdf


class Memory:
    def __init__(self):
        self.rows, self.files, self.messages = {}, {}, []

    def jobs(self):
        return list(self.rows.values())

    def get(self, key):
        return copy.deepcopy(self.rows.get(key))

    def save(self, job):
        if job["id"] in self.rows and self.rows[job["id"]]["rev"] != job["rev"]:
            raise common.Conflict
        job["rev"] += 1
        self.rows[job["id"]] = copy.deepcopy(job)

    def send(self, job, delay=0):
        self.messages.append({"id": job["id"], "rev": job["rev"]})

    def storage(self, key, method="GET", data=None, mime=None):
        if method == "PUT":
            self.files[key] = data
        elif method == "DELETE":
            self.files.pop(key, None)
        else:
            return self.files[key]


def post(db, title, url):
    return web.route({"path": "/jobs", "httpMethod": "POST",
                      "body": urlencode(dict(title=title, url=url))}, db)


@pytest.mark.parametrize("title,url", [(" ", "https://yadi.sk/i/a"), ("x", ""), ("", "")])
def test_required(title, url):
    db = Memory()
    response = post(db, title, url)
    assert response["statusCode"] == 400
    assert "Заполните" in response["body"]
    assert not db.rows and not db.messages


def test_bad_link_checked_in_background():
    db = Memory()
    response = post(db, "<script>1</script>", "invalid-url")
    assert response["statusCode"] == 303 and response["headers"]["Location"] == "/jobs"
    assert db.jobs()[0]["status"] == common.QUEUED
    assert "<script>" not in web.listing(db.jobs())
    msg = db.messages.pop()
    worker.process(db, msg)
    worker.process(db, msg)
    job = db.jobs()[0]
    assert job["status"] == common.FAILED and job["error"] == services.BAD_URL
    assert "Скачать PDF" not in web.listing([job])
    assert web.route({"path": "/pdf/" + job["id"], "httpMethod": "GET"}, db)["statusCode"] == 404


@pytest.mark.parametrize("url", ["http://localhost", "https://disk.yandex.ru.example.org/i/x",
                                 "https://disk.yandex.ru@localhost/i/a", "file:///etc/hosts"])
def test_foreign_urls(url):
    with pytest.raises(services.Invalid, match="Некорректная"):
        services.disk_url(url)


@pytest.mark.parametrize("status,meta,text", [
    (404, {}, "недоступен"), (403, {}, "недоступен"),
    (200, {"type": "file", "mime_type": "audio/mp4"}, "MP4"),
    (200, {"type": "dir", "mime_type": "video/mp4"}, "MP4")])
def test_disk_validation(status, meta, text):
    r = Mock(status_code=status)
    r.json.return_value = meta
    with patch.object(services.requests, "get", return_value=r):
        with pytest.raises(services.Invalid, match=text):
            services.disk_url("https://disk.yandex.ru/i/abc")


def test_two_jobs_and_download(tmp_path, monkeypatch):
    db = Memory()
    post(db, "Первая", "https://yadi.sk/i/x")
    # Задаём разные метки явно, даже если системные часы вернули одну миллисекунду.
    first = db.jobs()[0]
    first["created"] = (datetime.fromisoformat(first["created"]) - timedelta(seconds=2)).isoformat()
    post(db, "Вторая", "https://yadi.sk/i/x")
    sound = tmp_path / "a.ogg"
    sound.write_bytes(b"test")
    monkeypatch.setattr(services, "disk_url", lambda link: "some-url")
    monkeypatch.setattr(services, "extract", lambda u, d: [sound])
    monkeypatch.setattr(services, "recognize", lambda c, k: "op")
    results = iter([None, None, "исходный текст", "исходный текст"])
    monkeypatch.setattr(services, "check", lambda c, o: next(results))
    monkeypatch.setattr(services, "summarize", lambda c, t: "Итог.")
    for _ in range(2):
        worker.process(db, db.messages.pop(0))
    assert all(j["status"] == common.RUNNING for j in db.jobs())
    while db.messages:
        worker.process(db, db.messages.pop(0))
    assert len(db.files) == 2 and all(k.startswith("pdf/") for k in db.files)
    assert all(j["status"] == common.DONE for j in db.jobs())
    page = web.listing(db.jobs())
    assert page.index("Вторая") < page.index("Первая") and page.count("Скачать PDF") == 2
    key = db.jobs()[0]["id"]
    result = web.route({"path": "/pdf/" + key, "httpMethod": "GET"}, db)
    assert result["headers"]["Content-Type"] == "application/pdf"
    assert result["isBase64Encoded"] and result["body"].startswith("JVBER")
    gateway = web.route({"path": "/pdf/{id}", "pathParams": {"id": key}, "httpMethod": "GET"}, db)
    assert gateway == result
    unsafe = web.route({"path": "/pdf/{id}", "pathParams": {"id": "../tmp/x"}, "httpMethod": "GET"}, db)
    assert unsafe["statusCode"] == 404


def test_retry_limit(monkeypatch):
    def interrupted(*args):
        raise TimeoutError
    monkeypatch.setattr(services, "disk_url", interrupted)
    db = Memory()
    post(db, "Лекция", "https://yadi.sk/i/x")
    for _ in range(3):
        worker.process(db, db.messages.pop())
    assert db.jobs()[0]["status"] == common.FAILED and not db.messages


def test_chunks_and_transcript():
    text = "Распределённые приложения " * 1200
    pieces = list(services.chunks(text))
    assert max(map(len, pieces)) <= 10500 and " ".join(pieces) == text
    lines = [json.dumps({"result": {"final": {"alternatives": [{"text": "один"}]}}}),
             json.dumps({"result": {"finalRefinement": {
                 "finalIndex": "0", "normalizedText": {"alternatives": [{"text": "1."}]}}}})]
    assert services.transcript(lines) == "1."


def test_pdf_multipage():
    job = common.new_job("Лекция № 1 <A & B>", "url")
    data = render_pdf(job, "Проверка кириллицы и символов <>&. " * 500)
    assert data.startswith(b"%PDF-") and data.count(b"/Type /Page") >= 3
