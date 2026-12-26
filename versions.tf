terraform {
  required_version = ">= 1.6, < 2.0"
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.250.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
}

variable "cloud_id" {
  type = string
}

variable "folder_id" {
  type = string
}

variable "prefix" {
  type    = string
  default = "vvot25"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,21}[a-z0-9]$", var.prefix))
    error_message = "Префикс должен начинаться с буквы, содержать от 2 до 23 символов и заканчиваться буквой или цифрой."
  }
}
