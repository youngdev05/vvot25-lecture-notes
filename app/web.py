"""Единственная публичная точка входа — маршруты API Gateway."""
import base64
import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

from common import Cloud, DONE, FAILED, QUEUED, RUNNING, new_job

TEMPLATE = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
CSS = {QUEUED: "queued", RUNNING: "active", DONE: "done", FAILED: "failed"}
MSK = timezone(timedelta(hours=3))


def respond(body, status=200, mime="text/html; charset=utf-8", **headers):
    binary = isinstance(body, bytes)
    return {"statusCode": status, "isBase64Encoded": binary,
            "headers": {"Content-Type": mime, "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
                        **headers},
            "body": base64.b64encode(body).decode() if binary else body}


def form(error="", title="", url=""):
    alert = f'<p role="alert">{html.escape(error)}</p>' if error else ""
    return f"""
    <section class="intro">
      <p class="eyebrow">НОВАЯ ЗАДАЧА</p>
      <h1>Конспект лекции</h1>
      <p class="desc">Укажите ссылку на MP4 с Яндекс Диска.<br>Мы распознаем речь и соберём главное в PDF.</p>
    </section>
    <form method="post" action="/jobs" novalidate>
      <label for="title">Название лекции</label>
      <input id="title" name="title" maxlength="250" required value="{html.escape(title)}" placeholder="Например, введение в облачные технологии">
      <label for="url">Ссылка на видео</label>
      <input id="url" name="url" maxlength="2048" required value="{html.escape(url)}" placeholder="https://disk.yandex.ru/i/…" autocomplete="off">
      <small>Проверьте, что файл доступен всем по ссылке. Название и ссылка появятся в общем списке.</small>
      {alert}
      <button>Создать конспект <span aria-hidden="true">→</span></button>
    </form>"""


def render(content, listing=False):
    return TEMPLATE.replace("@@FORM@@", "" if listing else "selected").replace(
        "@@JOBS@@", "selected" if listing else "").replace("@@BODY@@", content)


def card(job):
    key, status = job["id"], job["status"]
    time = datetime.fromisoformat(job["created"]).astimezone(MSK).strftime("%d.%m.%Y · %H:%M:%S")
    extra = ""
    if status == DONE:
        extra = f'<a class="pdf" href="/pdf/{key}" download>↓ Скачать PDF</a>'
    if status == FAILED:
        extra = f'<div class="error">{html.escape(job["error"])}</div>'
    return f"""
    <article data-id="{key}">
      <div class="meta"><time>{time}</time><code>ID {key}</code></div>
      <div class="row"><div class="details"><h2>{html.escape(job["title"])}</h2>
      <div class="source">{html.escape(job["url"])}</div></div>
      <div class="result"><div class="status {CSS[status]}">{status}</div>{extra}</div></div>
    </article>"""


def listing(jobs):
    items = sorted(jobs, key=lambda x: x["created"], reverse=True)
    records = "".join(card(item) for item in items) or '<article>Здесь появятся созданные задачи.</article>'
    return render(f"""<div class="list">
      <p class="eyebrow">ОБЩИЙ СПИСОК　/　ВРЕМЯ МСК</p>
      <div class="toolbar"><h1>Задачи <b>{len(items)}</b></h1>
      <a class="refresh" href="/jobs">↻　Обновить</a><a class="add" href="/">＋　Создать</a></div>
      {records}</div>""", True)


def route(event, cloud):
    method, path = event["httpMethod"], event["path"]
    if method == "GET" and path == "/":
        return respond(render(form()))
    if method == "POST" and path == "/jobs":
        body = event.get("body") or ""
        if event.get("isBase64Encoded"):
            body = base64.b64decode(body).decode("utf-8", "replace")
        fields = parse_qs(body, keep_blank_values=True)
        title, url = (fields.get(k, [""])[0] for k in ("title", "url"))
        try:
            job = new_job(title, url)
        except ValueError as exc:
            return respond(render(form(str(exc), title, url)), 400)
        cloud.save(job)
        try:
            cloud.send(job)
        except Exception as exc:
            # Таймер восстанавливает отправку, даже если процесс остановится здесь.
            print("enqueue", job["id"], type(exc).__name__, getattr(exc, "code", ""))
        return respond("", 303, Location="/jobs")
    if method == "GET" and path == "/jobs":
        return respond(listing(cloud.jobs()))
    if method == "GET" and path == "/api/jobs":
        fields = ("id", "title", "url", "created", "status", "error")
        jobs = sorted(cloud.jobs(), key=lambda x: x["created"], reverse=True)
        data = [{k: j[k] for k in fields} for j in jobs]
        return respond(json.dumps(data, ensure_ascii=False), mime="application/json; charset=utf-8")
    if path == "/pdf/{id}":
        path = "/pdf/" + (event.get("pathParams") or {}).get("id", "")
    match = re.fullmatch(r"/pdf/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", path)
    if method == "GET" and match:
        key = match[1]
        job = cloud.get(key)
        if job and job["status"] == DONE:
            return respond(cloud.storage("pdf/" + key + ".pdf"), mime="application/pdf",
                           **{"Content-Disposition": f'attachment; filename="lecture-{key}.pdf"'})
    return respond(render("<h1>Документ не найден</h1>"), 404)


def handler(event, context):
    return route(event, Cloud(context.token["access_token"]))
