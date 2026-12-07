# ECS Fargate Spot module - Internal MCP tool server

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

# ECS Cluster
resource "aws_ecs_cluster" "mcp" {
  name = var.cluster_name

  setting {
    name  = "containerInsights"
    value = "enabled"
  }

  tags = {
    Name        = var.cluster_name
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# ECS Task Definition
resource "aws_ecs_task_definition" "mcp" {
  family                   = "triageai-mcp"
  cpu                      = var.cpu
  memory                   = var.memory
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  execution_role_arn       = aws_iam_role.ecs_execution.arn
  task_role_arn            = aws_iam_role.ecs_task.arn

  container_definitions = jsonencode([
    {
      name      = "triageai-mcp"
      image     = "${var.image_uri}:${var.image_tag}"
      essential = true
      portMappings = [
        {
          containerPort = var.container_port
          hostPort      = var.container_port
          protocol      = "tcp"
        }
      ]
      environment = concat([
        {
          name  = "MCP_TRANSPORT"
          value = "streamable-http"
        },
        {
          name  = "MCP_HOST"
          value = "0.0.0.0"
        },
        {
          name  = "MCP_PORT"
          value = var.container_port
        },
        {
          name  = "MCP_AUTH_TOKEN"
          value = var.environment_variables["MCP_AUTH_TOKEN"]
        }
      ], [for k, v in var.environment_variables : {
        name  = k
        value = v
      }])
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.mcp.name
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "mcp"
        }
      }
    }
  ])

  tags = {
    Name        = "triageai-mcp"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# ECS Task Execution Role
resource "aws_iam_role" "ecs_execution" {
  name               = "triageai-mcp-ecs-execution"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "ecs-tasks.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })

  managed_policy_arns = [
    "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
  ]

  tags = {
    Name        = "triageai-mcp-ecs-execution"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# ECS Task Role (for accessing SSM, etc.)
resource "aws_iam_role" "ecs_task" {
  name               = "triageai-mcp-ecs-task"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "ecs-tasks.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })

  tags = {
    Name        = "triageai-mcp-ecs-task"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# CloudWatch Log Group for MCP server
resource "aws_cloudwatch_log_group" "mcp" {
  name              = "/aws/ecs/triageai-mcp"
  retention_in_days = 30

  tags = {
    Name        = "triageai-mcp-logs"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# ECS Service
resource "aws_ecs_service" "mcp" {
  name            = var.service_name
  cluster         = aws_ecs_cluster.mcp.id
  task_definition = aws_ecs_task_definition.mcp.arn
  desired_count   = var.desired_count
  launch_type     = "FARGATE"

  network_configuration {
    subnets         = var.subnet_ids
    security_groups = var.security_group_ids
    assign_public_ip = false
  }

  load_balancers = []
  # Note: MCP server is internal, no ALB. App Runner connects via service discovery
  # or VPC connector.

  capacity_provider_strategy {
    capacity_provider = "FARGATE_SPOT"
    weight            = 1
  }

  depends_on = [
    aws_ecs_cluster.mcp
  ]

  tags = {
    Name        = var.service_name
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

output "cluster_arn" {
  description = "ARN of the ECS cluster"
  value       = aws_ecs_cluster.mcp.arn
}

output "service_arn" {
  description = "ARN of the ECS service"
  value       = aws_ecs_service.mcp.arn
}

output "task_definition_arn" {
  description = "ARN of the task definition"
  value       = aws_ecs_task_definition.mcp.arn
}