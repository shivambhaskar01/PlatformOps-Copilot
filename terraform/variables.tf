variable "environment" {
  type        = string
  description = "Target workspace/environment. Agents may only plan against non-prod."
  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be one of: dev, staging, prod."
  }
}

variable "payments_api_memory_limit" {
  type        = string
  description = "Memory limit for payments-api. Keep in sync with the measured working set."
  default     = "1280Mi"
}
