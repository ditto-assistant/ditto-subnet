# Reviewed production intent for the fast executor (runbook: README.md "Turn it on").
# Phase 1: create the two empty secret containers. The owner then sets both
# values from an SSO session; CI roles can never read or write them.
enable_fast_executor_secrets = true
