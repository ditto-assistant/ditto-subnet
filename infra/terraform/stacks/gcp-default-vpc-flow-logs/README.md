# Default VPC Flow Logs

This root owns logging for the auto-created subnets of the `default` VPC in
`ditto-app-dev`. The companion `gcp-gamma-default-vpc-flow-logs` root uses the
same configuration with its own project and state bucket. Use the existing
owner stacks for custom subnets.

Use the operator's Google ADC and keep saved plans private. On first adoption,
verify each subnet is imported and updated in place, with the only change
being `log_config`. An existing subnet changing its CIDR, purpose, private
access, or other network settings is outside this rollout.

This configuration uses 10% secondary sampling and five-minute aggregation.
Google's Compute Engine API sets the subnet logging fields read by the
compliance scanner. Check `logConfig.enable` with
`gcloud compute networks subnets list` and measure delivered log volume before
expanding the rollout to busier networks.
