variable "parameters" {
  description = "Map of parameter names to values (SecureString)"
  type        = map(string)
  default     = {}
}