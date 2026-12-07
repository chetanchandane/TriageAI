output "parameter_names" {
  description = "List of SSM parameter names"
  value       = [aws_ssm_parameter.secret[*].name]
}

output "parameter_arns" {
  description = "List of SSM parameter ARNs"
  value       = [aws_ssm_parameter.secret[*].arn]
}