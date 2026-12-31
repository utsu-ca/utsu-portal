# GCP Cloud Run Module

variable "project_id" {
  type = string
}

variable "region" {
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

# Service Accounts for inter-service auth and Cloud SQL access
resource "google_service_account" "services" {
  for_each = var.services

  account_id   = "${each.key}-sa"
  display_name = "${each.key} service account"
}

resource "google_project_iam_member" "cloudsql_client" {
  for_each = var.services

  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.services[each.key].email}"
}

# Grant services permission to call other services
resource "google_cloud_run_service_iam_member" "invoker" {
  for_each = var.services

  service  = google_cloud_run_service.services[each.key].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.services[each.key].email}"
}

# Cloud Run Services
resource "google_cloud_run_service" "services" {
  for_each = var.services

  name     = "${each.key}-${var.project_id}"
  location = var.region

  template {
    metadata {
      annotations = {
        "run.googleapis.com/cloudsql-instances" = google_sql_database_instance.main.connection_name
      }
    }

    spec {
      containers {
        image = var.image

        ports {
          container_port = 8080
        }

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
          name  = "PORTAL_SECRET"
          value = random_password.portal_secret.result
        }

        env {
          name  = "PORTAL_SERVICE_TOKEN"
          value = random_password.service_token.result
        }

        env {
          name  = "DATABASE_URL"
          value = "postgresql+psycopg://${google_sql_user.app.name}:${random_password.db_password.result}@/${google_sql_database.db.name}?host=/cloudsql/${google_sql_database_instance.main.connection_name}"
        }

        resources {
          limits = {
            cpu    = var.cpu
            memory = "${var.memory}Gi"
          }
        }
      }

      service_account_name = google_service_account.services[each.key].email
    }
  }

  traffic {
    percent         = 100
    latest_revision = true
  }

  autogenerate_revision_name = true
  depends_on                 = [google_project_iam_member.cloudsql_client]
}

# Cloud SQL (PostgreSQL 15)
resource "google_sql_database_instance" "main" {
  name             = "utsu-portal-db"
  database_version = "POSTGRES_15"
  region           = var.region

  settings {
    tier = "db-f1-micro"
  }

  deletion_protection = true
}

resource "google_sql_database" "db" {
  name     = "utsudb"
  instance = google_sql_database_instance.main.name
}

resource "google_sql_user" "app" {
  name     = "portal"
  instance = google_sql_database_instance.main.name
  password = random_password.db_password.result
}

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
  value = { for name, svc in google_cloud_run_service.services : name => svc.status[0].url }
}
