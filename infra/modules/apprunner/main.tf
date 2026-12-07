# App Runner module - Public Streamlit + LangGraph application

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

# App Runner service
resource "aws_apprunner_service" "app" {
  service_name = var.service_name

  source_configuration {
    image_repository {
      image_configuration {
        port = "8501"

        runtime_environment_variables = var.environment_variables
      }

      image_identifier = "${var.image_uri}:${var.image_tag}"
    }
    auto_deployments_enabled = false
  }

  instance_configuration {
    cpu    = var.instance_cpu
    memory = var.instance_memory
  }

  network_configuration {
    egress_configuration {
      egress_type = "DEFAULT"
    }
  }

  # VPC connector for internal MCP access
  dynamic "vpc_connector" {
    for_each = var.vpc_connector_arn == "" ? [] : [var.vpc_connector_arn]
    content {
      vpc_connector_arn = vpc_connector.value
    }
  }

  health_check {
    protocol = "HTTP"
    path     = "/_stcore/health"
    interval = 10
    timeout  = 5
    failure_threshold = 3
  }

  auto_scaling_configuration_name = "triageai-autoscaling"

  tags = {
    Name        = var.service_name
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# Auto-scaling configuration
resource "aws_apprunner_auto_scaling_configuration" "app" {
  auto_scaling_configuration_name = "triageai-autoscaling"
  max_concurrency                 = var.auto_scaling_max_concurrency
  min_size                        = 1
  max_size                        = 10

  tags = {
    Name        = "triageai-autoscaling"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# Environment variables (passed as source configuration)
resource "aws_apprunner_service" "app_env" {
  count = var.environment_variables == {} ? 0 : 1
  # This is a placeholder - env vars are typically set via source_configuration
  # App Runner doesn't support env vars as a separate resource easily
  # We'll handle env vars in the main prod module via source_configuration
}

output "service_arn" {
  description = "ARN of the App Runner service"
  value       = aws_apprunner_service.app.arn
}

output "service_url" {
  description = "URL of the App Runner service"
  value       = aws_apprunner_service.app.service_url
}

output "service_id" {
  description = "ID of the App Runner service"
  value       = aws_apprunner_service.app.service_id
}