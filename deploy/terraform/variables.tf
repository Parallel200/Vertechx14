variable "region" {
  description = "AWS region with a default VPC and subnet"
  type        = string
  default     = "ap-south-1"
}

variable "instance_type" {
  description = "Arm64 EC2 instance type"
  type        = string
  default     = "t4g.small"
}

variable "repo_url" {
  description = "Public Git repository to clone at first boot"
  type        = string
  default     = "https://github.com/Parallel200/Vertechx14.git"
}

variable "git_ref" {
  description = "Git branch or tag to deploy"
  type        = string
  default     = "main"
}
