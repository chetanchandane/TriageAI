variable "github_repository" {
  description = "GitHub repository in format owner/repo"
  type        = string
}

variable "github_branch" {
  description = "GitHub branch for deployment"
  type        = string
  default     = "main"
}

variable "image_tag" {
  description = "Docker image tag to deploy"
  type        = string
  default     = "latest"
}

variable "llm_gemini_api_key" {
  description = "Gemini API key (SecureString in SSM)"
  type        = string
  sensitive   = true
}

variable "llm_model" {
  description = "Gemini model name"
  type        = string
  default     = "gemini-2.5-pro"
}

variable "mcp_auth_token" {
  description = "MCP server bearer token (SecureString in SSM)"
  type        = string
  sensitive   = true
}

variable "resend_api_key" {
  description = "Resend API key (SecureString in SSM)"
  type        = string
  sensitive   = true
}

variable "resend_from_email" {
  description = "Resend from email address"
  type        = string
  default     = "TriageAI <noreply@triageai.local>"
}

variable "supabase_url" {
  description = "Supabase project URL (SecureString in SSM)"
  type        = string
  sensitive   = true
}

variable "supabase_anon_key" {
  description = "Supabase anon key (SecureString in SSM)"
  type        = string
  sensitive   = true
}

variable "supabase_service_role" {
  description = "Supabase service role key (SecureString in SSM)"
  type        = string
  sensitive   = true
}

variable "database_url" {
  description = "Database URL (SecureString in SSM)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "redis_url" {
  description = "Redis URL (SecureString in SSM)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "private_subnet_ids" {
  description = "List of private subnet IDs for ECS tasks"
  type        = list(string)
  default     = []
}

variable "otel_enabled" {
  description = "Enable OpenTelemetry tracing"
  type        = bool
  default     = false
}

variable "otel_exporter_otlp_endpoint" {
  description = "OTLP exporter endpoint"
  type        = string
  default     = "http://localhost:6006/v1/traces"
}