variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-east1"
}

variable "env" {
  type        = string
  description = "staging or prod"
  validation {
    condition     = contains(["staging", "prod"], var.env)
    error_message = "env must be staging or prod."
  }
}

variable "backend_image" {
  type        = string
  description = "Full image URI, set by CI (e.g. us-east1-docker.pkg.dev/<proj>/traveltogether/backend:<sha>)"
}
