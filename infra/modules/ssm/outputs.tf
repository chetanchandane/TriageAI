output "parameter_names" {
  description = "List of SSM parameter names"
  value       = [for name, param in aws_ssm_parameter.secret : param.name]
}

output "parameter_arns" {
  description = "List of SSM parameter ARNs"
  value       = [for name, param in aws_ssm_parameter.secret : param.arn]
}