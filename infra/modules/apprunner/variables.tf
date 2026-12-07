variable "service_name" {
  description = "App Runner service name"
  type        = string
  default     = "triageai-app"
}

variable "image_uri" {
  description = "ECR image URI for the app"
  type        = string
}

variable "image_tag" {
  description = "ECR image tag"
  type        = string
  default     = "latest"
}

variable "vpc_connector_arn" {
  description = "ARN of the VPC connector for internal MCP access"
  type        = string
  default     = ""
}

variable "environment_variables" {
  description = "Map of environment variables for the app"
  type        = map(string)
  default     = {}
}

variable "instance_cpu" {
  description = "App Runner vCPU"
  type        = string
  default     = "1 vCPU"
}

variable "instance_memory" {
  description = "App Runner memory"
  type        = string
  default     = "2 GB"
}

variable "auto_scaling_max_concurrency" {
  description = "Max concurrency for auto-scaling"
  type        = number
  default     = 100
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-2"
}