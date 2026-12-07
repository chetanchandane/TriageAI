# App Runner module - Public Streamlit + LangGraph application

# App Runner service
resource "aws_apprunner_service" "app" {
  service_name = var.service_name

  source_configuration {
    image_repository {
      image_configuration {
        port = "8501"

        runtime_environment_variables = var.environment_variables
      }

      image_identifier      = "${var.image_uri}:${var.image_tag}"
      image_repository_type = "ECR"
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

  health_check_configuration {
    protocol            = "HTTP"
    path                = "/_stcore/health"
    interval            = 10
    timeout             = 5
    unhealthy_threshold = 3
  }

  auto_scaling_configuration_arn = aws_apprunner_auto_scaling_configuration_version.app.arn

  tags = {
    Name        = var.service_name
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# Auto-scaling configuration (the _version suffix is required by the provider)
resource "aws_apprunner_auto_scaling_configuration_version" "app" {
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