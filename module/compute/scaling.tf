# CMP-001: CPU target tracking scaling policy
resource "aws_autoscaling_policy" "cpu_target_tracking" {
  count = var.enable_cpu_scaling ? 1 : 0

  name                   = "${var.project_name}-${var.environment}-cpu-scaling"
  autoscaling_group_name = aws_autoscaling_group.this.name
  policy_type            = "TargetTrackingScaling"

  estimated_instance_warmup = 120

  target_tracking_configuration {
    predefined_metric_specification {
      predefined_metric_type = "ASGAverageCPUUtilization"
    }

    target_value = var.cpu_target_value
  }
}
