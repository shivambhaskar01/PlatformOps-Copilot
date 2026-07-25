# Intentionally incomplete: this module exists so tf_fmt_check / tf_validate have
# something to look at, and so the change-review demo has a directory to point at.
# Real plans are graded from fixtures/terraform/plan.json when terraform is not installed.

locals {
  payments_labels = {
    "app.kubernetes.io/name"       = "payments-api"
    "app.kubernetes.io/part-of"    = "payments"
    "app.kubernetes.io/managed-by" = "terraform"
  }
}

resource "kubernetes_config_map" "payments_limits" {
  metadata {
    name      = "payments-limits"
    namespace = "payments"
    labels    = local.payments_labels
  }

  data = {
    memory_limit  = var.payments_api_memory_limit
    memory_request = "512Mi"
  }
}
