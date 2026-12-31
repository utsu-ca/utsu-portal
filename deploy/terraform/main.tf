# Multi-Cloud Terraform Configuration
# Deploy to Azure, GCP, and AWS with single configuration

terraform {
  required_version = ">= 1.0"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 3.0"
    }
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# ===== VARIABLES =====
variable "deployment_targets" {
  description = "Which clouds to deploy to: azure, gcp, aws"
  type        = set(string)
  default     = ["gcp"]
}

variable "image" {
  description = "Single container image built from the repository Dockerfile (switched per service via PORTAL_APP)"
  type        = string
}

variable "environment" {
  description = "Environment: dev, staging, prod"
  type        = string
  default     = "prod"
}

variable "region" {
  description = "Primary deployment region"
  type        = string
  default     = "us-central1"
}

variable "cpu" {
  type    = string
  default = "0.5"
}

variable "memory" {
  type    = string
  default = "1"
}

variable "enable_split_services" {
  description = "When false, deploys only the monolithic portal service; when true, deploys portal, authsvc, and mailsvc"
  type        = bool
  default     = false
}

# Cloud-specific variables (only required for enabled deployment_targets)
variable "azure_subscription_id" {
  type      = string
  sensitive = true
  default   = ""
}

variable "azure_resource_group" {
  type    = string
  default = ""
}

variable "azure_location" {
  type    = string
  default = "eastus"
}

variable "gcp_project" {
  type    = string
  default = ""
}

variable "aws_account_id" {
  type    = string
  default = ""
}

# ===== LOCALS =====

locals {
  deploy_to_azure = contains(var.deployment_targets, "azure")
  deploy_to_gcp   = contains(var.deployment_targets, "gcp")
  deploy_to_aws   = contains(var.deployment_targets, "aws")

  services = var.enable_split_services ? {
    portal  = "core:create_app"
    authsvc = "core.authsvc:create_auth_app"
    mailsvc = "core.mailsvc.service:create_mail_app"
  } : {
    portal = "core:create_app"
  }
}

# ===== AZURE CONTAINER APPS =====

provider "azurerm" {
  features {}
  skip_provider_registration = !local.deploy_to_azure
  subscription_id            = var.azure_subscription_id != "" ? var.azure_subscription_id : null
}

module "azure" {
  count = local.deploy_to_azure ? 1 : 0

  source = "./azure"

  resource_group_name = var.azure_resource_group
  location            = var.azure_location
  environment_name    = var.environment
  image               = var.image
  services            = local.services
  cpu                 = var.cpu
  memory              = var.memory
}

# ===== GCP CLOUD RUN =====

provider "google" {
  project = var.gcp_project != "" ? var.gcp_project : null
  region  = var.region
}

module "gcp" {
  count = local.deploy_to_gcp ? 1 : 0

  source = "./gcp"

  project_id = var.gcp_project
  region     = var.region
  image      = var.image
  services   = local.services
  cpu        = var.cpu
  memory     = var.memory
}

# ===== AWS FARGATE =====

provider "aws" {
  region = var.region
}

module "aws" {
  count = local.deploy_to_aws ? 1 : 0

  source = "./aws"

  region         = var.region
  cluster_name   = "utsu-portal-${var.environment}"
  image          = var.image
  services       = local.services
  cpu            = var.cpu
  memory         = var.memory
  aws_account_id = var.aws_account_id
}

# ===== OUTPUTS =====

output "endpoints" {
  description = "Service endpoints from deployed clouds"
  value = {
    azure = local.deploy_to_azure ? module.azure[0].service_urls : null
    gcp   = local.deploy_to_gcp ? module.gcp[0].service_urls : null
    aws   = local.deploy_to_aws ? module.aws[0].service_urls : null
  }
  sensitive = false
}

output "deployed_to" {
  description = "Clouds deployed to"
  value       = var.deployment_targets
}
