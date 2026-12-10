output "board_url" {
  description = "Public HTTPS URL for the board"
  value       = "https://board.${local.domain}"
}

output "hub_url" {
  description = "Public HTTPS URL for the hub"
  value       = "https://hub.${local.domain}"
}

output "instance_id" {
  description = "EC2 instance ID, for reading the console output"
  value       = aws_instance.web.id
}
