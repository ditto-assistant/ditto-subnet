# Bounded manual collector requests

The manual core prepares a single transfer under the existing offline-signed
collector policy. It is not a generic wallet API or a new destination approval. The Backroom bridge below uses the same bounded core.

Each public request file names a UUID, the exact previous operation ID, source
earning block, allocated bucket, alpha amount in integer rao, positive retained
stake floor, expiry block, and operator reason. Only an authenticated custody
operator may arm it. Request JSON alone grants no network access or authority.
Arming independently rechecks the prior successful chain effect and historical
earning, appends an event, and does not sign or broadcast. Unknown, failed,
expired, changed or stale prior claims refuse. The original failed canary and
proved replacement remain in the same journal unchanged.

Arming requires the SHA-256 of canonical request JSON (sorted keys, compact
separators) as `--confirm-manual-request`. The source must already exist in the
durable receipt journal. The amount cannot exceed its remaining bucket
entitlement, the signed maximum, or the available stake minus the retained
floor. Zero-allocated destinations refuse; arbitrary addresses are not accepted.

`--manual-readiness` reads the current operation cursor, observed stake and up
to 100 mature source earning rows. Its coordinates are inputs to a preview,
not approval or a fresh proof of each source. `--preview-manual-transfer` takes
the public request file and performs the same prior-effect/source/reserve checks
as arming, without changing the journal or loading a key. It returns the exact
canonical request digest needed for subsequent explicit confirmation. Both
read modes report no spending authority.

Execution requires the exact `--execute-manual-request` UUID and a private
`--selector-snapshot` path. Ordinary ticks may reconcile pending transactions
but return `manual_ready` without signing an unclaimed manual intent. Identity,
stake floor, maturity, spacing, fee cap and mortality are rechecked before the
exact signed bytes are committed, then broadcast once. Broadcast uncertainty
only permits reconciliation, not another signature. Terminal claims stop.

The private selector snapshot contains allowlisted public receipt coordinates,
not keys or signed bytes. Existing separate-user publisher/observer code can
durably deliver these to public Backroom receipt ingress. A snapshot is not a
published receipt; the independent historical chain checks must accept it.
The CLI-only observer requires its dedicated normal-consent OAuth grant;
no broad desktop token may be copied into it. The Backroom button uses the
keyless mailbox bridge below instead. Neither path is ready solely from a
selector snapshot: independent receipt publication must succeed.

This change does not install a signer runtime, arm an intent, reset a journal,
enable a timer, provision OAuth/IAM, or move funds. Backroom control wiring and
public audit verification remain tracked in SN-54/SN-55/SN-57.

`--observe-earnings-only` advances at most 32 independently verified finalized
blocks in the existing transfer journal without preparing or broadcasting any
transaction. It can continue after a spent manual/canary claim, so observation
does not have to slow to the daily spending frequency. Historical failures
roll back the scan; they never skip missing blocks or reset the cursor.


## Backroom button and automatic public receipt

Under **Emissions & treasury**, **Transfer to a service wallet** previews the
approved destination, amount and minimum alpha retained staked. The operator
must type the exact displayed amount-and-wallet confirmation and click
**Transfer once**. The live signed-in Backroom actor is recorded by the server;
read-only users and cross-origin requests cannot queue a transfer.

When custody cannot finish a request in one pass (a transient archive read, or
a broadcast still waiting for finality) it leaves the message unacknowledged
and immediately releases its lease, so Pub/Sub redelivers it under the
subscription's 15s-300s retry backoff. Before this, every such pass waited out
the 600s ack deadline: transfers with 19-20 sources took 25-35 minutes to reach
the chain, and one expired unsigned after eight deliveries. Each redelivery
reuses the same UUID and journal claim and never signs a second transaction.

Platform serializes confirmed requests in SQL before dispatch. A UUID binds
one immutable envelope, including previous claim, source, expiry and reason.
One pending claim or unpublished receipt blocks a second request. If delivery
of a queue publish or signer broadcast is unknown, retry uses the original
UUID/journal and signed bytes; it never creates an automatic replacement.
The dispatch-attempt timestamp commits before mailbox publication. A request
refused before that timestamp is guaranteed never attempted and does not block
another claim after resume. A timestamped attempt remains unresolved after a
lost publication ACK or later pause until custody supplies a terminal report;
a crash between reservation and publication is conservatively unresolved.
An intent expiring after arming stays in custody history and requires recovery.

For an intent that reached finalized expiry **without reserving any signed
operation**, the operator-only `scripts/treasury_expire_unsigned.py` can append
an audited closure. Stop the manual consumer, preserve a consistent private
backup, use its exact active policy/journal and request UUID, and supply
`EXPIRE UNSIGNED <uuid>` as the confirmation. The command refuses signed,
unresolved, changed, or unexpired claims. It neither resets history nor signs,
sends or queues a replacement. A new request still requires its own preview
and confirmation. See the [October 26 incident and recovery
procedure](audits/gamma-manual-expiry-20261026.md).

The default-off Google Pub/Sub bridge uses the attached VM identities, not
wallet credentials or copied desktop OAuth tokens. Platform can publish only
to `sn118-manual-requests` and consume only `sn118-manual-reports`. The transfer
signer has the inverse grants. Topics remain in `sn118-gamma-custody`; signer
network egress remains the existing restricted Google APIs and Finney policy.
The registration signer receives no mailbox authority. The worker observes
bounded finalized earnings but only executes an explicitly confirmed request.
Recurring collector timers remain stopped.

The return report contains only public settlement coordinates. It is not a
receipt proof: Platform's existing independent chain ingress verifies them
against the approved source policy and publishes the Gamma event. An archive
failure retries publication in SQL without re-invoking custody. A semantic
proof refusal stops publication for operator review. A wallet transfer does
not prove a provider purchase or credited GM balance.

### Separate deployment and enablement

1. Merge and verify the selected Platform/Backroom release, including migration
   `f4d95a6c827b` and the new read-only `get_treasury_manual_transfers` tool.
2. First review/apply the owner bootstrap delta: Pub/Sub API and metadata-only
   plan/resource-management apply custom roles for the existing protected
   infrastructure identities, with no payload or wallet permissions.
   Subscription creation includes the [documented topic attachment permission](https://docs.cloud.google.com/pubsub/docs/access-control). Then run
   the existing protected Gamma custody plan with **sealed** roles,
   runtime RPC egress unchanged/true and `gamma_manual_mailbox_enabled=true`.
   Review the entire private plan before apply. Never apply the repository's
   old bootstrap defaults over live sealed custody. Only the dedicated Platform
   API principal may receive the resource-specific publisher/subscriber grants.
   On the transfer host, resolve `pubsub.googleapis.com` through the already
   allowed restricted Google API VIP (`199.36.153.4`), retaining the public API
   hostname for TLS/SNI. The original custody bootstrap pins only Secret
   Manager; public Pub/Sub DNS addresses are intentionally blocked by sealed
   egress. Preserve existing `/etc/hosts` entries and refuse conflicting pins;
   add the single reviewed Pub/Sub mapping during manual runtime convergence.
   Verify the resolved address and normal TLS certificate validation before
   starting the worker. Do not widen the firewall or disable TLS verification.
   Pub/Sub is [supported by VPC Service Controls](https://docs.cloud.google.com/vpc-service-controls/docs/supported-products),
   and Google's [Private Google Access guidance](https://docs.cloud.google.com/vpc/docs/configure-private-google-access)
   defines the restricted VIP range. A credential-free TLS/API refusal proves
   connectivity only; require a fresh IAM-authenticated readiness report too.
3. Stage the exact merged worker/shared protocol on the existing signer with
   its journal, signed policy and numeric Secret Manager version unchanged.
   Install `sn118-treasury-manual.service`; its reviewed deployment drop-in must
   point to that exact source and existing venv. Keep automatic transfer timers
   **persistently masked**, not merely disabled:
   `systemctl mask --now sn118-collector@transfer.service sn118-collector@transfer.timer`.
   Stage `scripts/check-treasury-manual-mode.sh` alongside the reviewed unit;
   its pre-start guard requires both persistent masks. A rejected manual start
   leaves existing recurring units untouched; no conflict stop occurs before
   the guard. A later ordinary timer
   or service start therefore fails without stopping the manual consumer.
   Create the activation file only after inspecting effective unit configuration,
   masks and mailbox IAM. Returning to recurring mode requires deliberately
   stopping manual dispatch, reconciling all outstanding claims, removing manual
   enablement and then unmasking; do not unmask during manual mode.
4. Converge Platform with `platform_treasury_manual_enabled=true` and the exact
   project/request topic/report subscription defaults, via the owned deployment
   process. No new Backroom OAuth grant is required for this keyless bridge.
5. Read fresh public Backroom manual state: enabled, matching policy pin,
   no bridge error, no unresolved prior claim, positive approved entitlement.
   Do not call the button usable merely because default-off code is deployed.
   Verify the public receipt on the next operator-confirmed transfer; never
   replay the already-finalized canary or send another amount just for testing.

Stopping the manual service or disabling Platform dispatch prevents new
claims. Preserve pending journals and queued requests for reconciliation;
do not reset/delete financial history during rollback.

### Finney runtime upgrades

A Subtensor upgrade no longer needs a cold signature by default. Custody keeps
signing under the existing policy when its consumed signer surface is
byte-identical to the signed runtime's. The surface is the storage, events,
calls, matched indices and signed extensions in
`COLLECTOR_SIGNER_SURFACE`. Backroom `get_runtime_interface_report` shows the
same verdict as `treasury_signer.signs_on_this_runtime`.

If that surface moved, the button stays blocked with "Finney runtime changed".
That case still needs an audit and a new offline bundle; see
[the v484 record](audits/collector-finney-v484/README.md). Operators and agents
can queue a transfer through `preview_treasury_manual_transfer` followed by
`queue_treasury_manual_transfer`. The second tool is destructive and requires
the exact typed confirmation, which mirrors the button.

### Operator-managed standby (SN-534)

Use one operator and an exclusive maintenance window. Keep recurring collection
masked. The worker never changes VM power or IAM. Only use the drain marker on
a verified deployment containing this change. On older workers keep the host
online unless custody is independently refusing all admissions (see below).

1. **Wake before preview.** Check the approved instance ID, retained persistent
   disk, boot pin, policy and versioned journal against the maintenance record.
   From the authenticated operator workstation run

   ```sh
   gcloud compute instances start sn118-collector-transfer-signer \
     --project=sn118-gamma-custody --zone=us-central1-a
   ```

   On the host verify both recurring units remain masked and inactive, the
   enabled manual service is running without restart, and its actual journal
   and policy match the recorded pins. Never fall back to the default journal.
   From the workstation inspect the private result of
   `heyditto tools call sn118_backroom get_treasury_manual_transfers --endpoint ditto-dev --output json '{}'`.
   Require a transition from stale to a new, policy-matched observation before
   preview. Platform enforces 180 seconds of freshness on both preview and
   confirmation. Require manual enabled, recurring disabled, no bridge error,
   no blocker and usable readiness. If still stale after 180 seconds, or if
   custody reports a runtime refusal, stop the attempt. Leave the host up for
   diagnosis. Never queue to wake. Recent source proofs and bounded archive
   chunks run separately. A lagging cursor grants no spending authority.

2. **Drain on the host.** Run `sudo touch /run/sn118-treasury-manual.drain`.
   This suppresses new readiness while continuing to consume existing messages.
   An in-flight publication can still land. Wait for Backroom to report
   “Waiting for a fresh custody observation” and null readiness. The marker
   survives service restart and disappears on reboot. Restart the procedure
   after any unexpected restart or loss of the marker.

3. **Prove idle.** Keep admissions closed for at least the full subscription
   ack deadline (currently 600 seconds). Require repeated fresh
   `manual_draining` logs with `journal_idle=true`, a healthy bridge, no
   queued/dispatched/pending claims or missing receipts, and no changes to
   request identities or settlements. Platform checks all rows, beyond the
   recent list. An audit-pending row must have verified finalized movement
   and a published receipt. Never resubmit it to repair attribution.
   Require continuous zero undelivered messages and oldest unacked age for
   both requests and reports over that interval in Cloud Monitoring. Wait for
   samples covering the end of the interval. Gaps, errors or other operators
   mean stay online. Never pull messages as a probe.

4. **Park.** With the above evidence, stop only the manual service
   (`sudo systemctl stop sn118-treasury-manual`). Check no signer process
   remains, SQLite quick_check passes read-only on the active journal, and
   record the journal and policy checksums privately. Recheck stale admissions,
   both subscriptions and settlement history. If any check fails, restore
   the same service with the marker intact for reconciliation. Otherwise run

   ```sh
   gcloud compute instances stop sn118-collector-transfer-signer \
     --project=sn118-gamma-custody --zone=us-central1-a
   ```

   Verify TERMINATED and continued stale admission. To cancel a drain after
   reconciliation, remove only the marker and repeat wake checks. Never
   disable the service, clear the journal or discard a lease.

For a legacy worker already continuously blocked by a verified incompatible
runtime, require the same full request drain and independently verify all
journal intents and operations are settled before stopping the idle service.
Only blocker reports may still be flowing. Then wait for stale admission and
both subscriptions to empty before parking. Restore the service on uncertainty.
This exception ends as soon as the runtime or approval changes.

### Finney v502 triage, 2026-12-13 (no admission)

At finalized block 9715707
(`0x295639d6d69a41c2d5b9816f35a742ff109c85da61a2ebe1650de09ca1bc9584`),
the archive RPC returned code hash
`0x75c89480832a120dff0163a2abca837efd5b6ed6ea9da3e23ddb8efefff949d3`.
Compare exact post-state metadata to the v483 reference at 9346596 using
`runtime_interface(metadata, COLLECTOR_SIGNER_SURFACE)`. Transaction version
changed from 1 to 3. The changed entries are `call:Proxy.proxy`,
`storage:Proxy.Proxies` and `extrinsic:signed_extensions` (now includes
`CheckPqBinding`). Platform also rejected the treasury receipt surface at
9715711 because `Proxy.proxy` changed. Source emission remained readable.

A separate finalized `ProxyFilterRuntimeApi_get_proxy_filters(None)` read
at `0xbcb5e016bf817eb54da1d58ed6b59d543958b539c317295ee9bce86fbdabf3df`
returned eleven Transfer entries. In addition to the five expected calls
it included EVM deposit, transfer_gamma, three HashedAccounts checks and
Utility.batch_all. Registration also includes the checks and batch wrapper.
Review [upstream filters](https://github.com/RaoFoundation/subtensor/blob/5bc718c48d93444b17787504affebda7999fd53a/runtime/src/proxy_filters/mod.rs)
as a source lead only. A runtime-interface match alone cannot prove scope.

The archive shows this predates v502. At block 9442680 (v486), Transfer
had five entries and Registration four. At 9442681 (v488), the counts rose
to ten and eight and both proxy metadata entries above changed. Transaction
version stayed at 1 until 9570596 (v494), then changed again from 2 to 3
at 9693957 (v501). The v502 transition at 9695241 retained version 3.

Before reopening, remeasure the current finalized hash, verify matching build
and source provenance, audit both proxy filters including nested calls and
ownership implications, and obtain explicit custody review of any wider grant.
Check SDK encoding against offline signed-extension fixtures and exercise
receipt verification including rejected inner calls. Review the historical
read path across intervening upgrades independently. Ship verified Platform
decoding before enabling signing. Prepare a new offline collector policy and
matching manual approval, emission policy rebind and signed migration manifest.
Review the exact revision transition in `collector_migration.policy_transition`
while preserving the historical v482 to v483 edge. Migrate the existing journal
with
`scripts/treasury_migrate_collector_journal.py` under the approved ceremony,
and verify the Platform pin and wake gates above. Do not add the live hash
as a shortcut, reset the cursor, or submit a test payment.
