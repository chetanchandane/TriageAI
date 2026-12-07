variable "cluster_name" {
  description = "ECS cluster name"
  type        = string
  default     = "triageai-cluster"
}

variable "service_name" {
  description = "ECS service name"
  type        = string
  default     = "triageai-mcp"
}

variable "image_uri" {
  description = "ECR image URI for the MCP server"
  type        = string
}

variable "image_tag" {
  description = "ECR image tag"
  type        = string
  default     = "latest"
}

variable "subnet_ids" {
  description = "List of subnet IDs for the ECS tasks"
  type        = list(string)
}

variable "security_group_ids" {
  description = "List of security group IDs"
  type        = list(string)
}

variable "container_port" {
  description = "Container port for MCP server"
  type        = number
  default     = 8000
}

variable "cpu" {
  description = "CPU units for the MCP task"
  type        = number
  default     = 256
}

variable "memory" {
  description = "Memory in MB for the MCP task"
  type        = number
  default     = 512
}

variable "desired_count" {
  description = "Number of MCP tasks to run"
  type        = number
  default     = 1
}

variable "environment_variables" {
  description = "Map of environment variables for the MCP server"
  type        = map(string)
  default     = {}
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-2"
}