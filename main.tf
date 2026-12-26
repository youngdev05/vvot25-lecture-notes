locals {
  name  = "${var.prefix}-notes"
  table = "${local.name}-jobs"
  roles = {
    admin   = ["ymq.admin"]
    trigger = ["ymq.reader"]
    web     = ["ymq.writer"]
    worker  = ["ymq.writer", "ai.speechkit-stt.user", "ai.languageModels.user"]
  }
  grants = merge([for user, roles in local.roles : {
    for role in roles : "${user}-${role}" => { user = user, role = role }
  }]...)
}

resource "yandex_iam_service_account" "app" {
  for_each = local.roles
  name     = "${local.name}-${each.key}"
}

resource "yandex_resourcemanager_folder_iam_member" "access" {
  for_each  = local.grants
  folder_id = var.folder_id
  role      = each.value.role
  member    = "serviceAccount:${yandex_iam_service_account.app[each.value.user].id}"
}

# Только Terraform использует эту пару для управления YMQ.
resource "yandex_iam_service_account_static_access_key" "queue" {
  service_account_id = yandex_iam_service_account.app["admin"].id
  description        = "${local.name}-terraform-ymq"
  depends_on         = [yandex_resourcemanager_folder_iam_member.access]
}

resource "yandex_message_queue" "jobs" {
  name                       = "${local.name}-jobs"
  access_key                 = yandex_iam_service_account_static_access_key.queue.access_key
  secret_key                 = yandex_iam_service_account_static_access_key.queue.secret_key
  visibility_timeout_seconds = 480
  message_retention_seconds  = 86400
  receive_wait_time_seconds  = 5
}

resource "yandex_storage_bucket" "files" {
  bucket        = "${local.name}-${substr(sha256(var.folder_id), 0, 12)}"
  folder_id     = var.folder_id
  force_destroy = true
  max_size      = 5 * 1024 * 1024 * 1024

  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }

  lifecycle_rule {
    id      = "${local.name}-expire"
    enabled = true
    filter {
      prefix = "tmp/"
    }
    expiration {
      days = 1
    }
  }
}

resource "yandex_storage_bucket_iam_binding" "files" {
  for_each = { web = "storage.viewer", worker = "storage.editor" }
  bucket   = yandex_storage_bucket.files.bucket
  role     = each.value
  members  = ["serviceAccount:${yandex_iam_service_account.app[each.key].id}"]
}

resource "yandex_ydb_database_serverless" "db" {
  name                = "${local.name}-db"
  deletion_protection = false
  serverless_database {
    enable_throttling_rcu_limit = true
    throttling_rcu_limit        = 20
    storage_size_limit          = 1
  }
}

resource "yandex_ydb_database_iam_binding" "access" {
  database_id = yandex_ydb_database_serverless.db.id
  role        = "ydb.editor"
  members     = [for user in ["web", "worker"] : "serviceAccount:${yandex_iam_service_account.app[user].id}"]
}

# Таблица Document API создаётся в той же конфигурации с IAM-токеном из окружения.
resource "terraform_data" "table" {
  input = {
    endpoint = yandex_ydb_database_serverless.db.document_api_endpoint
    name     = local.table
  }
  triggers_replace = [yandex_ydb_database_serverless.db.id, local.table]
  provisioner "local-exec" {
    command = "python -B -m scripts.document_table create"
    environment = {
      YDB_DOCUMENT_ENDPOINT = self.input.endpoint
      JOBS_TABLE            = self.input.name
    }
  }
  provisioner "local-exec" {
    when    = destroy
    command = "python -B -m scripts.document_table delete"
    environment = {
      YDB_DOCUMENT_ENDPOINT = self.input.endpoint
      JOBS_TABLE            = self.input.name
    }
  }
}
