variable "aws_region" {
  type        = string
  description = "AWS region for ECS Fargate, RDS PostgreSQL, and S3 snapshots."
  default     = "us-east-1"
}

variable "project_name" {
  type    = string
  default = "pocket-desk-engine"
}

variable "container_image" {
  type        = string
  description = "ECR image URI for pocket-desk-engine."
}

variable "db_username" {
  type    = string
  default = "pocket"
}

variable "db_password" {
  type      = string
  sensitive = true
}

variable "snapshot_bucket_name" {
  type        = string
  description = "Globally unique S3 bucket name for Parquet and SHA-256 audit snapshots."
}
