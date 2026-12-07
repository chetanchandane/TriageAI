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