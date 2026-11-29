# AWS VPC Flow Logs

An operator with AWS SSO administers this root separately from AWS bootstrap.
The five Vanta-monitored VPCs are looked up in account `339713011188`. Each
publishes accepted and rejected traffic to a regional CloudWatch Logs group
with 400-day retention.

From this directory, set `AWS_PROFILE=ditto` and `AWS_REGION=us-east-1` for the
Terraform commands. Confirm the SSO identity, initialize the backend, and
review the saved plan before applying. A first plan should create four log
groups, one delivery role with its policy, and five VPC Flow Logs.

Verify the VPC-level settings with `aws ec2 describe-flow-logs` in all four
regions. For VPCs with traffic, check delivery status and the log group's
`AWS/Logs` `IncomingBytes` metric before extrapolating monthly ingestion.
