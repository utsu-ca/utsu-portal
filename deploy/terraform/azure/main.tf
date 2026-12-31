# Azure Container Apps Module
# Deploys services to Azure Container Apps with DAPR

variable "resource_group_name" {
  type = string
}

variable "location" {
  type = string
}

variable "environment_name" {
  type = string
}

variable "image" {
  type = string
}

variable "services" {
  type        = map(string)
  description = "Map of service name to PORTAL_APP factory string"
}

variable "cpu" {
  type = string
}

variable "memory" {
  type = string
}

# Data source for resource group
data "azurerm_resource_group" "rg" {
  name = var.resource_group_name
}

# Container App Environment
resource "azurerm_container_app_environment" "env" {
  name                = "utsu-portal-env-${var.environment_name}"
  location            = data.azurerm_resource_group.rg.location
  resource_group_name = data.azurerm_resource_group.rg.name
}

# Container Apps for each service
resource "azurerm_container_app" "services" {
  for_each = var.services

  name                         = "${each.key}-${var.environment_name}"
  container_app_environment_id = azurerm_container_app_environment.env.id
  resource_group_name          = data.azurerm_resource_group.rg.name
  revision_mode                = "Single"

  secret {
    name  = "portal-secret"
    value = random_password.portal_secret.result
  }

  secret {
    name  = "service-token"
    value = random_password.service_token.result
  }

  secret {
    name  = "database-url"
    value = "postgresql+psycopg://${azurerm_postgresql_flexible_server.db[0].administrator_login}:${random_password.db_password.result}@${azurerm_postgresql_flexible_server.db[0].fqdn}:5432/utsudb"
  }

  template {
    container {
      name   = each.key
      image  = var.image
      cpu    = tonumber(var.cpu)
      memory = "${var.memory}Gi"

      env {
        name  = "PORTAL_APP"
        value = each.value
      }

      env {
        name  = "PORTAL_STORE"
        value = "sql"
      }

      env {
        name  = "PORTAL_SERVERLESS"
        value = "1"
      }

      env {
        name  = "PORTAL_TELEMETRY_MODE"
        value = "flush"
      }

      env {
        name        = "PORTAL_SECRET"
        secret_name = "portal-secret"
      }

      env {
        name        = "PORTAL_SERVICE_TOKEN"
        secret_name = "service-token"
      }

      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
    }
  }

  ingress {
    allow_insecure_connections = false
    external_enabled           = true
    target_port                = 8080
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  dapr {
    enabled = true
    app_id  = each.key
  }
}

# PostgreSQL 15 Database
resource "azurerm_postgresql_flexible_server" "db" {
  count               = 1
  name                = "utsu-portal-db-${var.environment_name}"
  location            = data.azurerm_resource_group.rg.location
  resource_group_name = data.azurerm_resource_group.rg.name

  administrator_login    = "utsuadmin"
  administrator_password = random_password.db_password.result

  sku_name   = "B_Standard_B1ms"
  storage_mb = 32768
  version    = "15"
}

# Random secrets
resource "random_password" "portal_secret" {
  length  = 48
  special = false
}

resource "random_password" "service_token" {
  length  = 32
  special = false
}

resource "random_password" "db_password" {
  length  = 32
  special = false
}

# Outputs
output "service_urls" {
  value = { for name, app in azurerm_container_app.services : name => app.ingress[0].fqdn }
}
