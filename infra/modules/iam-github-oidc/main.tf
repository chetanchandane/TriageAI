# IAM OIDC module - GitHub Actions authentication for TriageAI
# Creates an OIDC provider for GitHub and an IAM role that GitHub Actions can assume

# ECR repository ARNs for push/pull permissions

# App Runner service ARN for deployment permissions

# OIDC Provider for GitHub Actions
resource "aws_iam_openid_connect_provider" "github" {
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97e343d6826917681441"] # GitHub Actions thumbprint
  url             = "https://token.actions.githubusercontent.com"

  tags = {
    Name        = "github-actions"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# IAM Role for GitHub Actions
resource "aws_iam_role" "github_actions" {
  name = "triageai-github-actions"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Federated = aws_iam_openid_connect_provider.github.arn
        }
        Action = "sts:AssumeRoleWithWebIdentity"
        Condition = {
          StringEquals = {
            "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          }
          StringLike = {
            "token.actions.githubusercontent.com:sub" = "repo:${var.repository}:${var.branch}"
          }
        }
      }
    ]
  })

  tags = {
    Name        = "triageai-github-actions"
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}

# ECR push/pull permissions
resource "aws_iam_role_policy" "ecr" {
  name = "triageai-github-actions-ecr"
  role = aws_iam_role.github_actions.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "ecr:GetAuthorizationToken"
        ]
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability",
          "ecr:GetDownloadUrlForLayer",
          "ecr:BatchGetImage",
          "ecr:PutImage",
          "ecr:InitiateLayerUpload",
          "ecr:UploadLayerPart",
          "ecr:CompleteLayerUpload"
        ]
        Resource = var.ecr_repository_arns
      }
    ]
  })
}

# App Runner deployment permissions
resource "aws_iam_role_policy" "apprunner" {
  name = "triageai-github-actions-apprunner"
  role = aws_iam_role.github_actions.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "apprunner:StartDeployment",
          "apprunner:GetService",
          "apprunner:ListServices"
        ]
        Resource = var.apprunner_service_arn
      }
    ]
  })
}

# CloudWatch Logs permissions (for deployment logging)
resource "aws_iam_role_policy" "logs" {
  name = "triageai-github-actions-logs"
  role = aws_iam_role.github_actions.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents"
        ]
        Resource = "arn:aws:logs:${var.region}:*:log-group:/aws/apprunner/*"
      }
    ]
  })
}