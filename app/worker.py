"""Каждое сообщение описывает конкретную версию задачи, но не содержит её файлы."""
import json
import subprocess
import tempfile
import time
from datetime import datetime

import services
from common import Cloud, Conflict, DONE, FAILED, FINAL, RUNNING
from document import render_pdf

ERRORS = {
    "prepare": "Не удалось загрузить видео или извлечь звуковую дорожку.",
    "start": "Не удалось передать аудио в SpeechKit.",
    "poll": "Ошибка при распознавании речи в SpeechKit.",
    "notes": "Не удалось составить конспект в Yandex AI Studio.",
    "pdf": "Не удалось создать или сохранить PDF."
}


def temporary(job, name):
    return f"tmp/{job['id']}/{name}"


def put_text(cloud, key, text):
    cloud.storage(key, "PUT", text.encode(), "text/plain; charset=utf-8")


def cleanup(cloud, job):
    if not job.get("files"):
        return
    for key in job["files"]:
        if key.startswith("tmp/" + job["id"] + "/"):
            cloud.storage(key, "DELETE")
    job["files"] = []
    cloud.save(job)


def finish(cloud, job, error=""):
    job.update(status=FAILED if error else DONE, error=error, busy=False, stage="end")
    job.pop("operations", None)
    cloud.save(job)
    cleanup(cloud, job)


def reserve(cloud, job, keys):
    # Манифест сохраняется до PUT, чтобы таймер убрал файлы и после прерывания процесса.
    job["files"] = sorted(set(job.get("files", [])).union(keys))
    cloud.save(job)


def advance(cloud, job):
    stage = job["stage"]
    if stage == "prepare":
        url = services.disk_url(job["url"])
        with tempfile.TemporaryDirectory() as folder:
            parts = services.extract(url, folder)
            keys = [temporary(job, f"{i}.ogg") for i in range(len(parts))]
            reserve(cloud, job, keys)
            for key, part in zip(keys, parts):
                cloud.storage(key, "PUT", part.read_bytes(), "audio/ogg")
        job.update(stage="start", operations=[], count=len(keys))
    elif stage == "start":
        index = len(job["operations"])
        operation = services.recognize(cloud, temporary(job, f"{index}.ogg"))
        job["operations"].append(operation)
        if index + 1 == job["count"]:
            job.update(stage="poll", part=0)
            return 6
    elif stage == "poll":
        i = job["part"]
        text = services.check(cloud, job["operations"][i])
        if text is None:
            return 8
        key = temporary(job, f"speech-{i}.txt")
        reserve(cloud, job, [key])
        put_text(cloud, key, text)
        job["part"] += 1
        if job["part"] == job["count"]:
            job.update(stage="notes", level=0, index=0)
    elif stage == "notes":
        level, i = job["level"], job["index"]
        if level == 0:
            source = " ".join(cloud.storage(temporary(job, f"speech-{n}.txt")).decode()
                              for n in range(job["count"])).strip()
        else:
            source = cloud.storage(temporary(job, f"merge-{level}.txt")).decode()
        if not source:
            raise services.Invalid("В записи не удалось распознать речь.")
        chunks = list(services.chunks(source))
        current = temporary(job, f"note-{level}-{i}.txt")
        reserve(cloud, job, [current])
        put_text(cloud, current, services.summarize(cloud, chunks[i]))
        if i + 1 < len(chunks):
            job["index"] += 1
        elif len(chunks) == 1:
            job.update(stage="pdf", result=current)
        else:
            merged = "\n".join(cloud.storage(temporary(job, f"note-{level}-{n}.txt")).decode()
                               for n in range(len(chunks)))
            if len(merged) >= len(source):
                raise services.Invalid("Не удалось сократить конспект длинной записи.")
            key = temporary(job, f"merge-{level + 1}.txt")
            reserve(cloud, job, [key])
            put_text(cloud, key, merged)
            job.update(level=level + 1, index=0)
    elif stage == "pdf":
        notes = cloud.storage(job["result"]).decode()
        cloud.storage("pdf/" + job["id"] + ".pdf", "PUT", render_pdf(job, notes), "application/pdf")
        finish(cloud, job)
    return 0


def expired(job):
    return time.time() - datetime.fromisoformat(job["created"]).timestamp() >= 13 * 60


def process(cloud, message):
    job = cloud.get(message["id"])
    if not job or job["rev"] != message["rev"] or job["status"] in FINAL or job.get("busy"):
        return
    if expired(job):
        return finish(cloud, job, "Превышено время обработки лекции. Повторите попытку.")
    job.update(busy=True, status=RUNNING)
    cloud.save(job)
    print("job", job["id"], job["stage"], job["rev"])
    try:
        delay = advance(cloud, job)
        if job["status"] in FINAL:
            return
        job["tries"] = 0
    except Conflict:
        raise
    except services.Invalid as error:
        return finish(cloud, job, str(error))
    except Exception as error:
        if job["status"] in FINAL:
            raise
        reason = getattr(getattr(error, "response", None), "status_code", None)
        reason = reason or getattr(error, "returncode", None) or getattr(error, "errno", None)
        job["diagnostic"] = f'{job["stage"]}: {type(error).__name__} {reason or ""}'
        print("stage failed", job["diagnostic"])
        job["tries"] += 1
        if job["tries"] >= 3 or isinstance(error, subprocess.TimeoutExpired):
            return finish(cloud, job, ERRORS[job["stage"]])
        delay = 5 * job["tries"]
    job["busy"] = False
    cloud.save(job)
    cloud.send(job, delay)


def sweep(cloud):
    for job in cloud.jobs():
        try:
            if job["status"] in FINAL:
                cleanup(cloud, job)
            elif time.time() - job["updated"] > (430 if job.get("busy") else 60):
                if expired(job):
                    finish(cloud, job, "Истекло время обработки задачи. Повторите попытку.")
                else:
                    job["busy"] = False
                    cloud.save(job)
                    cloud.send(job)
        except Conflict:
            continue
        except Exception as error:
            print("recovery failed", job["id"], type(error).__name__)


def handler(event, context):
    cloud = Cloud(context.token["access_token"])
    for message in event["messages"]:
        if "message" not in message["details"]:
            sweep(cloud)
            continue
        try:
            process(cloud, json.loads(message["details"]["message"]["body"]))
        except Conflict:
            pass
    return {"ok": True}
