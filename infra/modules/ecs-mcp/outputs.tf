output "cluster_arn" {
  description = "ARN of the ECS cluster"
  value       = aws_ecs_cluster.mcp.arn
}

output "service_arn" {
  description = "ARN of the ECS service"
  value       = aws_ecs_service.mcp.arn
}

output "task_definition_arn" {
  description = "ARN of the task definition"
  value       = aws_ecs_task_definition.mcp.arn
}