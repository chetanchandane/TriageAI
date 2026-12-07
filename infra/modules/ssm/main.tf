# SSM Parameter Store module - Secrets management for TriageAI
# Stores sensitive values as SecureString parameters

variable "parameters" {
  description = "Map of parameter names to values (SecureString)"
  type        = map(string)
  default     = {}
}

variable "parameter_names" {
  description = "List of parameter names (without /triageai/ prefix) that should exist"
  type        = list(string)
  default     = []
}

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

# Output parameter names (not values, for security)
output "parameter_names" {
  description = "List of SSM parameter names"
  value       = [aws_ssm_parameter.secret[*].name]
}

# Output parameter ARNs
output "parameter_arns" {
  description = "List of SSM parameter ARNs"
  value       = [aws_ssm_parameter.secret[*].arn]
}