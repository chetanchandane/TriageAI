variable "repository" {
  description = "GitHub repository in format owner/repo"
  type        = string
}

variable "branch" {
  description = "GitHub branch allowed to assume the role"
  type        = string
  default     = "main"
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-2"
}

variable "ecr_repository_arns" {
  description = "List of ECR repository ARNs"
  type        = list(string)
  default     = []
}

variable "apprunner_service_arn" {
  description = "ARN of the App Runner service"
  type        = string
  default     = ""
}