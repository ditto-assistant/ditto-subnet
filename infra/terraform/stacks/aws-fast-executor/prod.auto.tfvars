# Reviewed production intent for the fast executor (runbook: README.md "Turn it on").
# Phase 1: the two secret containers. The owner sets both values from an SSO
# session; CI roles can never read or write them.
enable_fast_executor_secrets = true

# Phase 2: the host (one g6.xlarge) serving executor v3, the tools head and the
# shadow CPM packer behind Caddy. gcp-platform's fast_executor_hostname must
# match and point a DNS-only record at output fast_executor_public_ip.
# Off for one reviewed apply: the instance is replaced so its first boot runs
# the doc pointer server and anonymous model pulls (README, Operate).
enable_fast_executor = false
executor_hostname    = "fast-executor.heyditto.ai"
# Replacement in progress (README, Operate: new code needs a new instance), so
# the first boot picks up the doc pointer server (#3681, #3682) and anonymous
# model pulls: termination protection off for the reviewed off/on applies;
# the re-enable PR restores the default (true).
deletion_protection = false
