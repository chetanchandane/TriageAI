# ECR module - Container registry for TriageAI images
# Creates the app repository (default name list is overridable per env).

# ECR repositories
resource "aws_ecr_repository" "repo" {
  for_each = toset(var.repository_names)

  name                 = each.value
  image_tag_mutability = "MUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }

  tags = {
    Name        = each.value
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# Lifecycle policy: keep the last 5 images per repository.
# Separate resource in the AWS provider — not a block inside the repository.
resource "aws_ecr_lifecycle_policy" "repo" {
  for_each   = toset(var.repository_names)
  repository = aws_ecr_repository.repo[each.value].name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Keep last 5 images"
        selection = {
          tagStatus   = "any"
          countType   = "imageCountMoreThan"
          countNumber = 5
        }
        action = { type = "expire" }
      }
    ]
  })
}