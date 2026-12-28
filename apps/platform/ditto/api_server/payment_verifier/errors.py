"""Exception hierarchy for the upload-payment verifier."""

from __future__ import annotations


class PaymentVerifierError(Exception):
    """Base exception for :mod:`ditto.api_server.payment_verifier`.

    Concrete subclasses cover the specific failure modes the verifier
    discriminates between. A generic catch-all handler in
    :mod:`ditto.api_server.middleware.error_envelope` maps this base
    class so future subclasses surface a typed envelope code even if a
    specific handler is not yet registered for them.
    """


# --- Chain-side discovery ---


class PaymentNotFoundOnChain(PaymentVerifierError):
    """Raised when the claimed payment extrinsic does not exist on chain.

    This can happen when:
    - The miner sent a ``block_hash`` / ``block_number`` / ``extrinsic_index``
      triple that never corresponded to a real extrinsic (typo or forgery).
    - The block was reorganised out from under the miner before the upload
      reached the API (rare on finney; documented as miner risk).
    - The extrinsic index sits past the last extrinsic in the block.
    - Pylon's archive node has not caught up to the claimed block yet.
    """


class PaymentExtrinsicFailed(PaymentVerifierError):
    """Raised when the extrinsic exists but emitted ``ExtrinsicFailed``.

    This can happen when:
    - The miner's coldkey held insufficient balance at signing time.
    - The destination address was malformed and the runtime rejected the
      transfer post-finalization.
    - Any other dispatch-time failure landed an ``ExtrinsicFailed`` event
      in the same block instead of ``ExtrinsicSuccess``.
    """


# --- Claim correctness ---


class PaymentCallTypeMismatch(PaymentVerifierError):
    """Raised when the extrinsic is not a ``Balances.transfer_keep_alive``.

    This can happen when:
    - The miner pointed the upload at the wrong extrinsic in the block
      (e.g. a ``System.remark`` or ``Subtensor.set_weights`` extrinsic).
    - A modified miner CLI attempted to substitute a no-op or alternative
      transfer call (``transfer_allow_death``, ``Transfer``) hoping the
      verifier would accept it.
    """


class PaymentAmountMismatch(PaymentVerifierError):
    """Raised when a non-amnestied payment differs from its reserved TAO fee."""


class PaymentRecoveryExpired(PaymentVerifierError):
    """Raised when an unconsumed finalized proof is more than 24 hours old."""


class PaymentDestinationMismatch(PaymentVerifierError):
    """Raised when the transfer destination is not the configured send address.

    This can happen when:
    - The miner CLI was misconfigured and paid to a different address.
    - A modified miner CLI redirected the payment to a third-party
      address while still attempting to upload.
    - The platform rotated its receive address between the quote and the
      payment without communicating the change (operator-side regression).
    """


class PaymentSignerMismatch(PaymentVerifierError):
    """Raised when the extrinsic signer is not the hotkey's on-chain coldkey.

    This can happen when:
    - A different coldkey funded the upload for a hotkey it does not own
      (collusion attempt or compromised-coldkey scenario).
    - The miner's wallet was misconfigured and signed the transfer from
      a sibling coldkey rather than the hotkey owner.
    - The chain returned an SS58 string with a different network prefix
      than the extrinsic signer (canonicalisation bug; investigate
      before treating as adversarial).
    """


# --- Persistence-side outcomes ---


class PaymentReplayedError(PaymentVerifierError):
    """Raised when the payment proof has already been consumed.

    Detected at the database boundary: the composite primary key on
    ``evaluation_payments(block_hash, extrinsic_index)`` rejects the
    INSERT when the same on-chain payment has already funded a prior
    upload. The queries layer catches the integrity error, matches the
    PK constraint name, and re-raises this typed error so the envelope
    handler can surface a clean ``HTTP 402`` + error code ``3207`` to
    the miner.

    Living in the verifier's error module keeps the 32xx payment family
    in one file even though the raise site is in :mod:`ditto.db.queries`.

    This can happen when:
    - The miner re-submits an upload using a payment proof previously
      consumed (intentional retry against a successful prior upload).
    - The CLI retried a POST after a transient client-side error even
      though the original call had committed the row on the server.
    - An attacker who sniffed a miner's signed upload re-posted it
      ahead of the legit miner (closes the cross-endpoint replay window
      described in threat-model G10; the attack ends as a no-op
      DoS-style nuisance because the agent still attributes to the
      original hotkey).
    """


class UploadCreditRefused(PaymentReplayedError):
    """Raised when a free upload credit cannot pay for this upload.

    The message is written for the miner and is sent to them, unlike the other
    errors here. This can happen when:
    - The credit already paid for another upload.
    - The coldkey that owns the credit does not own this hotkey on chain.
    """


class UploadCreditExpired(PaymentRecoveryExpired):
    """Raised when a free upload credit is past its expiry date.

    The message is written for the miner and is sent to them.
    """
