terraform {
  required_version = "= 1.13.11"
  required_providers {
    aws = {
      source  = "registry.opentofu.org/hashicorp/aws"
      version = "= 5.100.0"
    }
    google = {
      source  = "registry.opentofu.org/hashicorp/google"
      version = "= 7.36.0"
    }
    azurerm = {
      source  = "registry.opentofu.org/hashicorp/azurerm"
      version = "= 3.117.1"
    }
  }
}

variable "run_id" {
  type = string
  validation {
    condition     = can(regex("^[a-f0-9]{16}$", var.run_id))
    error_message = "Expected a 16-character lowercase hexadecimal run ID."
  }
}

locals {
  name = "mcc${var.run_id}"
}

provider "aws" {
  region                      = "us-east-1"
  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  s3_use_path_style           = true
  max_retries                 = 0
  endpoints {
    ec2            = "http://127.0.0.1:4566"
    iam            = "http://127.0.0.1:4566"
    sts            = "http://127.0.0.1:4566"
    secretsmanager = "http://127.0.0.1:4566"
    kinesis        = "http://127.0.0.1:4566"
    sfn            = "http://127.0.0.1:4566"
    logs           = "http://127.0.0.1:4566"
    route53        = "http://127.0.0.1:4566"
    dynamodb       = "http://127.0.0.1:4566"
    s3             = "http://127.0.0.1:4566"
  }
}

provider "google" {
  # A non-default universe skips the provider's public OpenID userinfo probe.
  universe_domain                  = "localhost"
  project                          = "sre-local"
  region                           = "us-central1"
  user_project_override            = false
  storage_custom_endpoint          = "http://127.0.0.1:4588/storage/v1/"
  kms_custom_endpoint              = "http://127.0.0.1:4588/v1/"
  pubsub_custom_endpoint           = "http://127.0.0.1:4588/v1/"
  monitoring_custom_endpoint       = "http://127.0.0.1:4588/"
  logging_custom_endpoint          = "http://127.0.0.1:4588/v2/"
  service_usage_custom_endpoint    = "http://127.0.0.1:4588/v1/"
  resource_manager_custom_endpoint = "http://127.0.0.1:4588/v1/"
  cloud_billing_custom_endpoint    = "http://127.0.0.1:4588/v1/"
}

provider "azurerm" {
  features {}
  use_cli                    = false
  skip_provider_registration = true
  environment                = "stack"
  metadata_host              = "localhost:4577"
  subscription_id            = "00000000-0000-0000-0000-000000000001"
  tenant_id                  = "00000000-0000-0000-0000-000000000002"
  client_id                  = "11111111-1111-1111-1111-111111111111"
  client_secret              = "floci-az-dev-secret"
}
