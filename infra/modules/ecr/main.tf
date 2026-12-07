# ECR module - Container registry for TriageAI images
# Creates two repositories: triageai-app and triageai-mcp

variable "repository_names" {
  description = "List of ECR repository names to create"
  type        = list(string)
  default     = ["triageai-app", "triageai-mcp"]
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-2"
}

# ECR repositories
resource "aws_ecr_repository" "repo" {
  for_each = toset(var.repository_names)

  name               = each.value
  image_tag_mutability = "MUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }

  lifecycle_policy {
    policy = jsonencode({
      rules = [
        {
          rulePriority = 1
          description  = "Keep last 5 images"
          selection = {
            tagStatus     = "any"
            countType     = "imageCountMoreThan"
            countNumber   = 5
          }
          action = { type = "expire" }
        }
      ]
    })
  }

  tags = {
    Name        = each.value
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

output "repository_urls" {
  description = "ECR repository URLs"
  value = { for name, repo in aws_ecr_repository.repo : name => repo.repository_url }
}

output "repository_arns" {
  description = "ECR repository ARNs"
  value = { for name, repo in aws_ecr_repository.repo : name => repo.arn }
}