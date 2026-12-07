variable "repository_names" {
  description = "List of ECR repository names to create"
  type        = list(string)
  default     = ["triageai-app"]
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-east-2"
}