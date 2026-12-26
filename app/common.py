"""Общие операции YDB, YMQ и Object Storage от имени сервисного аккаунта."""
import json
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from document_api import DocumentAPIError, call

QUEUED = "В очереди"
RUNNING = "В обработке"
DONE = "Успешно завершено"
FAILED = "Ошибка"
FINAL = (DONE, FAILED)


class Conflict(Exception):
    """Другой вызов уже изменил ту же версию задачи."""


def new_job(title, url):
    if not title.strip() or not url.strip():
        raise ValueError("Заполните оба обязательных поля.")
    if len(title) > 250 or len(url) > 2048:
        raise ValueError("Сократите название до 250 символов, а ссылку до 2048.")
    return dict(id=str(uuid.uuid4()), title=title.strip(), url=url.strip(),
                created=datetime.now(timezone.utc).isoformat(), status=QUEUED,
                stage="prepare", rev=0, tries=0, error="")


class Cloud:
    def __init__(self, token):
        self.token = token
        self.bucket = "https://storage.yandexcloud.net/" + os.environ["BUCKET"] + "/"

    def db(self, action, **data):
        for attempt in range(3):
            try:
                return call(os.environ["YDB_DOCUMENT_ENDPOINT"], self.token, action,
                            {"TableName": os.environ["JOBS_TABLE"], **data})
            except DocumentAPIError as e:
                if attempt == 2 or (e.status < 500 and e.status != 429):
                    raise
                time.sleep(0.35 * 2 ** attempt)

    def save(self, job):
        old = job["rev"]
        updated = dict(job, rev=old + 1, updated=int(time.time()))
        item = {"key": {"S": job["id"]}, "rev": {"N": str(old + 1)},
                "data": {"S": json.dumps(updated, ensure_ascii=False)}}
        condition = ({"ConditionExpression": "rev = :n", "ExpressionAttributeValues": {":n": {"N": str(old)}}}
                     if old else {"ConditionExpression": "attribute_not_exists(#k)",
                                  "ExpressionAttributeNames": {"#k": "key"}})
        try:
            self.db("PutItem", Item=item, **condition)
        except DocumentAPIError as e:
            if "ConditionalCheckFailed" in e.code:
                raise Conflict from e
            raise
        job.update(updated)

    def get(self, key):
        result = self.db("GetItem", Key={"key": {"S": key}}, ConsistentRead=True)
        return json.loads(result["Item"]["data"]["S"]) if "Item" in result else None

    def jobs(self):
        cursor = {}
        while True:
            page = self.db("Scan", **cursor)
            for record in page.get("Items", []):
                yield json.loads(record["data"]["S"])
            if not page.get("LastEvaluatedKey"):
                return
            cursor = {"ExclusiveStartKey": page["LastEvaluatedKey"]}

    def send(self, job, delay=0):
        queue = os.environ["QUEUE_URL"]
        data = urlencode({"Action": "SendMessage", "QueueUrl": queue,
                          "MessageBody": json.dumps({"id": job["id"], "rev": job["rev"]}),
                          "DelaySeconds": delay}).encode()
        request = Request("https://message-queue.api.cloud.yandex.net/", data=data,
                          headers={"X-YaCloud-SubjectToken": self.token,
                                   "Content-Type": "application/x-www-form-urlencoded"})
        with urlopen(request, timeout=10) as response:
            response.read()

    def storage(self, key, method="GET", data=None, mime=None):
        headers = {"Authorization": "Bearer " + self.token}
        if mime:
            headers["Content-Type"] = mime
        req = Request(self.bucket + quote(key, safe="/"), data=data, method=method, headers=headers)
        with urlopen(req, timeout=60) as response:
            return response.read()
