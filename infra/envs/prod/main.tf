# TriageAI Production Infrastructure - AWS us-east-2
# Deploys: App Runner (public) + ECS Fargate Spot (internal MCP)

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
  backend "s3" {
    bucket         = "triageai-terraform-state"
    key            = "prod/terraform.tfstate"
    region         = "us-east-2"
    dynamodb_table = "triageai-terraform-lock"
    encrypt        = true
  }
}

provider "aws" {
  region = "us-east-2"
}

# =============================================================================
# ECR Repositories
# =============================================================================
module "ecr" {
  source = "../../modules/ecr"

  repository_names = ["triageai-app", "triageai-mcp"]
  region           = "us-east-2"
}

# =============================================================================
# SSM Parameter Store (Secrets)
# =============================================================================
module "ssm" {
  source = "../../modules/ssm"

  parameters = {
    llm_gemini_api_key     = var.llm_gemini_api_key
    mcp_auth_token         = var.mcp_auth_token
    resend_api_key         = var.resend_api_key
    resend_from_email      = var.resend_from_email
    supabase_url           = var.supabase_url
    supabase_anon_key      = var.supabase_anon_key
    supabase_service_role  = var.supabase_service_role
    database_url           = var.database_url
    redis_url              = var.redis_url
  }
}

# =============================================================================
# IAM OIDC for GitHub Actions
# =============================================================================
module "iam_github_oidc" {
  source = "../../modules/iam-github-oidc"

  repository = var.github_repository
  branch     = var.github_branch
  region     = "us-east-2"

  ecr_repository_arns = [
    module.ecr.repository_arns["triageai-app"],
    module.ecr.repository_arns["triageai-mcp"]
  ]
  apprunner_service_arn = module.apprunner.service_arn
}

# =============================================================================
# App Runner - Public Streamlit + LangGraph
# =============================================================================
module "apprunner" {
  source = "../../modules/apprunner"

  service_name   = "triageai-app"
  image_uri      = module.ecr.repository_urls["triageai-app"]
  image_tag      = var.image_tag
  region         = "us-east-2"
  instance_cpu   = "1 vCPU"
  instance_memory = "2 GB"

  environment_variables = {
    LLM_GEMINI_API_KEY   = "/triageai/llm_gemini_api_key"
    LLM_MODEL            = var.llm_model
    DATABASE_URL         = "/triageai/database_url"
    SUPABASE_URL         = "/triageai/supabase_url"
    SUPABASE_ANON_KEY    = "/triageai/supabase_anon_key"
    SUPABASE_SERVICE_ROLE_KEY = "/triageai/supabase_service_role"
    RESEND_API_KEY       = "/triageai/resend_api_key"
    RESEND_FROM_EMAIL    = "/triageai/resend_from_email"
    MCP_SERVER_URL       = "http://triageai-mcp.internal:8000/mcp"
    MCP_AUTH_TOKEN       = "/triageai/mcp_auth_token"
    REDIS_URL            = "/triageai/redis_url"
    OTEL_ENABLED         = var.otel_enabled
    OTEL_EXPORTER_OTLP_ENDPOINT = var.otel_exporter_otlp_endpoint
    OTEL_SERVICE_NAME    = "triageai-app"
  }

  # VPC connector for internal MCP access (created below)
  vpc_connector_arn = aws_vpc_connector.mcp_connector.arn
}

# =============================================================================
# ECS Fargate Spot - Internal MCP Tool Server
# =============================================================================
module "ecs_mcp" {
  source = "../../modules/ecs-mcp"

  cluster_name   = "triageai-cluster"
  service_name   = "triageai-mcp"
  image_uri      = module.ecr.repository_urls["triageai-mcp"]
  image_tag      = var.image_tag
  subnet_ids     = var.private_subnet_ids
  security_group_ids = [aws_security_group.mcp.id]
  region         = "us-east-2"
  cpu            = 256
  memory         = 512
  desired_count  = 1

  environment_variables = {
    MCP_TRANSPORT = "streamable-http"
    MCP_HOST      = "0.0.0.0"
    MCP_PORT      = "8000"
    MCP_AUTH_TOKEN = "/triageai/mcp_auth_token"
  }
}

# =============================================================================
# VPC Resources (for internal MCP communication)
# =============================================================================

# Use default VPC
data "aws_vpc" "default" {
  filter {
    name   = "isDefault"
    values = ["true"]
  }
}

# Private subnets for MCP (use default VPC private subnets)
data "aws_subnets" "private" {
  filter {
    vpc_id     = data.aws_vpc.default.id
    tag:Name   = "*private*"
  }
}

# Fallback: if no private subnets tagged, use all subnets
locals {
  private_subnet_ids = length(data.aws_subnets.private.ids) > 0
    ? data.aws_subnets.private.ids
    : data.aws_subnets.default.ids
}

# Security group for MCP (allow App Runner to connect)
resource "aws_security_group" "mcp" {
  name        = "triageai-mcp-sg"
  description = "Allow App Runner to connect to MCP server"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port   = 8000
    to_port     = 8000
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/8"]  # App Runner VPC connector range
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name        = "triageai-mcp-sg"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# VPC Connector for App Runner to reach MCP
resource "aws_vpc_connector" "mcp_connector" {
  name        = "triageai-mcp-connector"
  description = "VPC connector for App Runner to reach MCP server"
  subnet_ids  = var.private_subnet_ids
  security_groups = [aws_security_group.mcp.id]

  tags = {
    Name        = "triageai-mcp-connector"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# =============================================================================
# Variables (with defaults where sensible)
# =============================================================================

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
  default     = ""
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

# =============================================================================
# Outputs
# =============================================================================

output "app_runner_url" {
  description = "Public URL of the App Runner service"
  value       = module.apprunner.service_url
}

output "app_runner_arn" {
  description = "ARN of the App Runner service"
  value       = module.apprunner.service_arn
}

output "ecs_service_arn" {
  description = "ARN of the ECS MCP service"
  value       = module.ecs_mcp.service_arn
}

output "github_actions_role_arn" {
  description = "ARN of the IAM role for GitHub Actions"
  value       = module.iam_github_oidc.role_arn
}

output "ecr_repository_urls" {
  description = "ECR repository URLs"
  value       = module.ecr.repository_urls
}

output "ssm_parameter_names" {
  description = "SSM parameter names"
  value       = module.ssm.parameter_names
}