# SN118 Owner delegate commissioning

This isolated GCP owner bootstrap creates a software Ed25519 signing key.
No VM, scheduler, application identity, IAM grant, private key file or chain
transaction is involved. The public key is the 32-byte AccountId on Finney.
Peyton authorized the bootstrap, possession proof and 600-block delay.
Neither this approval nor the proof authorizes an allocation.

## Trust and scope

Use the authenticated custody operator in the dedicated project, never a
collector deployment identity. Keep the owner coldkey with its existing
custodian. Cloud KMS prevents private key export. It cannot inspect Subtensor
calls, and inherited IAM administrators can re-enable or use the key. Review
effective IAM and audit exemptions **before** creating it. Abort on unexpected
principals or existing keys. A disabled version is the resting state.
The Owner proxy covers other management calls and other subnets owned by the
same account. The 600-block notice period is enforced by the chain only after
the owner grants that exact proxy. Never substitute Any or a shorter delay.

## One-time ceremony

1. Use the protected owner bootstrap procedure in
   [Gamma custody](../../../docs/gamma-custody-isolation.md) with the separate
   GCS prefix in this root. Use the reviewed, merged source and private saved
   plans. Check the active gcloud and ADC identities, project, provider lock,
   absence of variable overrides and default workspace.
2. Run `terraform init -lockfile=readonly` and `terraform validate`.
   Inspect `terraform plan -var=commission_for_proof=true -out=proof.plan`.
   The initial plan must only create the API, KMS audit config, ring, key and
   version. Apply that exact file under the custody operator's identity.
3. **Before signing**, prepare and inspect `terraform plan -out=seal.plan`
   with defaults. Require a single in-place version change to DISABLED.
   Arrange fail-closed cleanup that applies this saved plan on exit, including
   on verification failure. If interrupted, check live state and seal first.
   Never retry an ambiguous creation or replace a version.
4. Run `bash proof.sh` with OpenSSL 3+ and gcloud. It only signs a fixed,
   domain-separated public message. Independently check the signature and
   SS58 conversion. Save the public receipt privately. This proves possession,
   not approval of any transaction.
5. Apply the saved seal plan immediately, confirm version 1 is DISABLED, check
   Cloud Audit Logs for the signature, and require a default no-op plan.
   Only then give the owner the public address through verified channels.
   Check the finalized proxy tuple before relying on it.

## Future activation is separate

Keep this key disabled. A later activation needs reviewed enforcement of
the Finney genesis, SN118, exact call bytes, allowed Gamma targets, aggregate
cap and owner floor, plus independent announcement monitoring, rejection and
revocation. No application may use this proof script as a general signer.
Disable the version and have the owner revoke the exact delegate if custody
is uncertain. Replacing a version requires a new address and owner grant.
