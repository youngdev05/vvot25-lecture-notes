data "archive_file" "web" {
  type        = "zip"
  output_path = "${path.module}/web.zip"
  dynamic "source" {
    for_each = toset(["web.py", "common.py", "document_api.py", "index.html"])
    content {
      filename = source.value
      content  = file("${path.module}/app/${source.value}")
    }
  }
}

data "archive_file" "worker" {
  type        = "zip"
  output_path = "${path.module}/worker.zip"
  source_dir  = "${path.module}/app"
  excludes    = ["__pycache__", "web.py", "index.html"]
}

locals {
  env = {
    BUCKET                = yandex_storage_bucket.files.bucket
    YDB_DOCUMENT_ENDPOINT = terraform_data.table.output.endpoint
    JOBS_TABLE            = terraform_data.table.output.name
    QUEUE_URL             = yandex_message_queue.jobs.id
    FOLDER_ID             = var.folder_id
  }
  packages = {
    web    = data.archive_file.web
    worker = data.archive_file.worker
  }
}

resource "yandex_function" "app" {
  for_each           = local.packages
  name               = "${local.name}-${each.key}"
  runtime            = "python312"
  entrypoint         = "${each.key}.handler"
  memory             = each.key == "web" ? 256 : 1024
  execution_timeout  = each.key == "web" ? 30 : 420
  concurrency        = 1
  user_hash          = each.value.output_sha256
  service_account_id = yandex_iam_service_account.app[each.key].id
  environment        = local.env

  content {
    zip_filename = each.value.output_path
  }
  depends_on = [
    yandex_ydb_database_iam_binding.access,
    yandex_storage_bucket_iam_binding.files,
    yandex_resourcemanager_folder_iam_member.access
  ]
}

resource "yandex_function_iam_binding" "invoke" {
  for_each    = { web = "gateway", worker = "trigger" }
  function_id = yandex_function.app[each.key].id
  role        = "serverless.functions.invoker"
  members = [
    "serviceAccount:${each.key == "web" ? yandex_iam_service_account.gateway.id : yandex_iam_service_account.app["trigger"].id}"
  ]
}

resource "yandex_function_trigger" "queue" {
  name = "${local.name}-dispatch"
  message_queue {
    queue_id           = yandex_message_queue.jobs.arn
    service_account_id = yandex_iam_service_account.app["trigger"].id
    batch_cutoff       = "0"
    batch_size         = "1"
    visibility_timeout = "480"
  }
  function {
    id                 = yandex_function.app["worker"].id
    service_account_id = yandex_iam_service_account.app["trigger"].id
    tag                = "$latest"
  }
  depends_on = [yandex_function_iam_binding.invoke]
}

resource "yandex_function_trigger" "watchdog" {
  name = "${local.name}-watchdog"
  timer {
    cron_expression = "*/2 * * * ? *"
  }
  function {
    id                 = yandex_function.app["worker"].id
    service_account_id = yandex_iam_service_account.app["trigger"].id
    tag                = "$latest"
  }
  depends_on = [yandex_function_iam_binding.invoke]
}

resource "yandex_iam_service_account" "gateway" {
  name = "${local.name}-gateway"
}

resource "yandex_api_gateway" "notes" {
  name = "${local.name}-api"
  spec = jsonencode({
    openapi = "3.0.0"
    info    = { title = local.name, version = "1.0" }
    paths = { for path, methods in {
      "/"         = ["get"]
      "/jobs"     = ["post", "get"]
      "/api/jobs" = ["get"]
      "/pdf/{id}" = ["get"]
      } : path => { for method in methods : method => {
        parameters = path == "/pdf/{id}" ? [{ name = "id", in = "path", required = true, schema = { type = "string" } }] : []
        responses  = { "default" = { description = "Ответ приложения" } }
        "x-yc-apigateway-integration" = {
          type               = "cloud_functions"
          function_id        = yandex_function.app["web"].id
          service_account_id = yandex_iam_service_account.gateway.id
        }
      } }
    }
  })
  depends_on = [yandex_function_iam_binding.invoke, yandex_function_trigger.queue, yandex_function_trigger.watchdog]
}

output "app_url" {
  value = "https://${yandex_api_gateway.notes.domain}"
}
output "bucket" {
  value = yandex_storage_bucket.files.bucket
}
