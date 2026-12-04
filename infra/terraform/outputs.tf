output "alb_dns_name" {
  value       = aws_lb.alb.dns_name
  description = "Public ALB DNS name for mobile pocket access and Telegram webhooks."
}

output "rds_endpoint" {
  value       = aws_db_instance.postgres.endpoint
  description = "Private RDS PostgreSQL 16 endpoint."
}

output "snapshot_bucket" {
  value       = aws_s3_bucket.snapshots.bucket
  description = "S3 bucket storing daily Parquet and audit-log snapshots."
}
