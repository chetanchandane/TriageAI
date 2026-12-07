# SSM Parameter Store module - Secrets management for TriageAI
# Stores sensitive values as SecureString parameters

# Create SSM parameters
resource "aws_ssm_parameter" "secret" {
  for_each = var.parameters

  name  = "/triageai/${each.key}"
  type  = "SecureString"
  value = each.value

  tags = {
    Name        = each.key
    project     = "triageai"
    environment = "prod"
    managed_by  = "terraform"
  }
}