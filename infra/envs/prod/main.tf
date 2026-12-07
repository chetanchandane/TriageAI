# TriageAI Production Infrastructure - AWS us-east-2
# Deploys: App Runner (public Streamlit + LangGraph) + ECR + SSM + GitHub OIDC.
#
# Architecture note (Sprint 20): the ECS Fargate Spot MCP service was removed.
# After the single-shot restructure the app never calls a networked MCP server —
# context_prep_node and the write nodes call mcp_tools.* in-process, and the app
# image runs chroma-mcp-server + mcp_tools.mcp_server as local stdio
# subprocesses. The internal MCP service, its VPC connector, the security group,
# and the subnet plumbing existed only to reach it, so they are gone too.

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

  repository_names = ["triageai-app"]
  region           = "us-east-2"
}

# =============================================================================
# SSM Parameter Store (Secrets)
# =============================================================================
module "ssm" {
  source = "../../modules/ssm"

  parameters = {
    llm_gemini_api_key    = var.llm_gemini_api_key
    resend_api_key        = var.resend_api_key
    resend_from_email     = var.resend_from_email
    supabase_url          = var.supabase_url
    supabase_anon_key     = var.supabase_anon_key
    supabase_service_role = var.supabase_service_role
    database_url          = var.database_url
    redis_url             = var.redis_url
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

  ecr_repository_arns   = [module.ecr.repository_arns["triageai-app"]]
  apprunner_service_arn = module.apprunner.service_arn
}

# =============================================================================
# App Runner - Public Streamlit + LangGraph
# =============================================================================
module "apprunner" {
  source = "../../modules/apprunner"

  service_name    = "triageai-app"
  image_uri       = module.ecr.repository_urls["triageai-app"]
  image_tag       = var.image_tag
  region          = "us-east-2"
  instance_cpu    = "1 vCPU"
  instance_memory = "2 GB"

  # OPEN ITEM (Phase B — do NOT apply before this is resolved): every value
  # under "/triageai/..." is an SSM parameter PATH but is currently wired as a
  # plain runtime_environment_variables entry. The app would read the literal
  # path string as its secret. These must move to
  # image_configuration.runtime_environment_secrets (valueFrom) with an App
  # Runner instance role granting ssm:GetParameter on each. MCP_SERVER_URL and
  # MCP_AUTH_TOKEN are removed outright: no networked MCP service exists.
  environment_variables = {
    LLM_MODEL                   = var.llm_model
    RESEND_FROM_EMAIL           = var.resend_from_email
    OTEL_ENABLED                = var.otel_enabled ? "true" : "false"
    OTEL_EXPORTER_OTLP_ENDPOINT = var.otel_exporter_otlp_endpoint
    OTEL_SERVICE_NAME           = "triageai-app"
    # Secrets (Phase B: convert to runtime_environment_secrets + valueFrom)
    LLM_GEMINI_API_KEY        = "/triageai/llm_gemini_api_key"
    DATABASE_URL              = "/triageai/database_url"
    SUPABASE_URL              = "/triageai/supabase_url"
    SUPABASE_ANON_KEY         = "/triageai/supabase_anon_key"
    SUPABASE_SERVICE_ROLE_KEY = "/triageai/supabase_service_role"
    RESEND_API_KEY            = "/triageai/resend_api_key"
    REDIS_URL                 = "/triageai/redis_url"
  }
}