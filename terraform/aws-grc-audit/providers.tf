# Provider + Terraform version pinning for the ohmgym-grc-jml-audit stack.
#
# Grants GRC analysts read-only DynamoDB access to JML onboarding/offboarding
# and license-reclaim audit tables via a standalone IAM assume-role.
# IAM Identity Center permission sets live in terraform/aws-identity-center/.

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = var.tags
  }
}
