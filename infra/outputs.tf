output "app_url" {
  description = "Open this in a browser: UI at /, API docs at /docs"
  value       = google_cloud_run_v2_service.backend.uri
}
