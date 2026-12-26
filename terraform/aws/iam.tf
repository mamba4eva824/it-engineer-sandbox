# IAM execution role + scoped policies for ohmgym-activation-workflow.

data "aws_iam_policy_document" "lambda_assume_role" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda_exec" {
  name               = "${var.name_prefix}-lambda-exec"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
  description        = "Execution role for the ohmgym-activation-workflow Lambda."
}

data "aws_iam_policy_document" "lambda_logs" {
  statement {
    effect  = "Allow"
    actions = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [
      "${aws_cloudwatch_log_group.lambda.arn}:*",
    ]
  }
}

resource "aws_iam_role_policy" "lambda_logs" {
  name   = "${var.name_prefix}-logs"
  role   = aws_iam_role.lambda_exec.id
  policy = data.aws_iam_policy_document.lambda_logs.json
}

data "aws_iam_policy_document" "secrets_read" {
  statement {
    effect  = "Allow"
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      "${var.slack_bot_token_secret_arn}-*",
      var.slack_bot_token_secret_arn,
      "${var.okta_api_client_id_secret_arn}-*",
      var.okta_api_client_id_secret_arn,
      "${var.okta_api_key_id_secret_arn}-*",
      var.okta_api_key_id_secret_arn,
      "${var.okta_api_private_key_secret_arn}-*",
      var.okta_api_private_key_secret_arn,
      "${var.okta_webhook_secret_arn}-*",
      var.okta_webhook_secret_arn,
    ]
  }
}

resource "aws_iam_role_policy" "secrets_read" {
  name   = "${var.name_prefix}-secrets-read"
  role   = aws_iam_role.lambda_exec.id
  policy = data.aws_iam_policy_document.secrets_read.json
}
