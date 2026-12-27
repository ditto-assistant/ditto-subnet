"""A free credit is found, offered and used before any payment is possible."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ditto.api_models import (
    EvalPricingResponse,
    UploadAgentResponse,
    UploadCheckResponse,
)
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.upload_credits import (
    UploadCreditProof,
    UploadCreditsResponse,
    UploadCreditView,
)
from ditto.miner_cli.__main__ import main
from ditto.miner_cli.errors import (
    ApiResponseError,
    PaymentReplayedError,
    TransientApiError,
    UploadAgentRejectedError,
)
from ditto.miner_cli.models import (
    PaymentReceipt,
    PreflightCheckResult,
    PreflightResult,
)

HOTKEY = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
DEST = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
EXPIRES = datetime(2027, 3, 27, 12, tzinfo=UTC)
U = "ditto.miner_cli.commands.upload"


def _credit(
    name: str = "doctors", *, state="unspent", days: int = 0, ref: int = 1, **more
) -> UploadCreditView:
    return UploadCreditView(
        original_agent_name=name,
        original_agent_version=5,
        state=state,
        granted_at=EXPIRES - timedelta(days=90),
        expires_at=EXPIRES + timedelta(days=days),
        proof=(
            UploadCreditProof(
                block_hash=f"0x{ref:064x}", block_number=1, extrinsic_index=0
            )
            if state == "unspent"
            else None
        ),
        **more,
    )


def _answer(*credits, registered=True, owner=True) -> UploadCreditsResponse:
    return UploadCreditsResponse(
        hotkey_registered=registered, owner_known=owner, credits=list(credits)
    )


class Upload:
    """``ditto upload`` with a fake Platform and a chain that must stay unused."""

    def __init__(self, tar: Path) -> None:
        self.tar = tar
        self.sha = "ab" * 32
        self.pay = MagicMock(
            return_value=PaymentReceipt(
                block_hash="0x" + "cd" * 32, block_number=42, extrinsic_index=3
            )
        )
        self.api = MagicMock()
        self.api.get_cla_status.return_value = None
        self.api.get_submission_terms.return_value = None
        self.api.post_upload_credits.return_value = _answer()
        self.api.post_upload_check.side_effect = self._check
        self.api.post_upload_agent.side_effect = self._upload
        self.api.get_eval_pricing.return_value = EvalPricingResponse(
            amount_rao=40_000_000, send_address=DEST
        )

    def _check(self, body) -> UploadCheckResponse:
        return UploadCheckResponse(
            ok=True,
            error_codes=[],
            messages=[],
            payment_required=body.payment_block_hash is None,
            admission_token=uuid4(),
        )

    def _upload(self, **form) -> UploadAgentResponse:
        return UploadAgentResponse(
            agent_id=uuid4(),
            version=6,
            status=AgentStatus.UPLOADED,
            payment_disposition=(
                "consumed"
                if form["payment"] == self.pay.return_value
                else "credit_consumed"
            ),
        )

    def run(self, *flags: str) -> int:
        client = MagicMock()
        client.return_value.__enter__.return_value = self.api
        client.return_value.__exit__.return_value = False
        wallet = MagicMock()
        wallet.hotkey.sign.return_value = bytes(64)
        handle = SimpleNamespace(
            hotkey_ss58=HOTKEY, coldkey_name="cold", hotkey_name="hot"
        )
        preflight = PreflightResult(
            sha256=self.sha,
            file_size_bytes=10,
            checks=(PreflightCheckResult(name="ok", passed=True, detail="ok"),),
        )
        with (
            patch(f"{U}.ApiClient", client),
            patch(f"{U}.load_wallet", return_value=(handle, wallet)),
            patch(f"{U}.run_preflight", return_value=preflight),
            patch(f"{U}.preflight_payment_signer"),
            patch(f"{U}.submit_eval_payment", self.pay),
            patch(f"{U}.time.sleep"),
        ):
            return main(
                [
                    "upload",
                    "--path",
                    str(self.tar),
                    "--name",
                    "doctors",
                    "--coldkey",
                    "cold",
                    "--hotkey",
                    "hot",
                    *flags,
                ]
            )

    @property
    def used(self) -> str:
        return self.api.post_upload_agent.call_args.kwargs["payment"].block_hash

    @property
    def checks(self) -> list:
        return [call.args[0] for call in self.api.post_upload_check.call_args_list]


def _refused(code: int) -> UploadCheckResponse:
    return UploadCheckResponse(ok=False, error_codes=[code], messages=["refused"])


@pytest.fixture
def upload(tmp_path, monkeypatch, answers) -> Upload:  # noqa: ARG001
    monkeypatch.setenv("DITTO_CLI_CONFIG_PATH", str(tmp_path / "config.json"))
    tar = tmp_path / "agent.tgz"
    tar.write_bytes(b"tar")
    return Upload(tar)


@pytest.fixture
def answers(monkeypatch):
    """Scripted answers; an unexpected question fails the test."""
    queue: list[str] = []

    def ask(_prompt: str = "") -> str:
        assert queue, "the CLI asked an unexpected question"
        return queue.pop(0)

    monkeypatch.setattr("builtins.input", ask)
    return queue


@pytest.mark.parametrize("answer", ["", "y", "YES"])
def test_the_credit_is_offered_and_used(upload, answers, capsys, answer) -> None:
    upload.api.post_upload_credits.return_value = _answer(_credit())
    answers.append(answer)

    assert upload.run() == 0

    upload.pay.assert_not_called()
    assert upload.used == f"0x{1:064x}"
    output = capsys.readouterr()
    assert (
        "You have a free upload credit (from doctors v5, expires March 27, 2027). "
        "Use it? [Y/n]" in output.err
    )
    assert "paid with your free upload credit; no TAO was sent" in output.err
    assert "0x" not in output.err + output.out


@pytest.mark.parametrize("flag", ["--use-credit", "--yes"])
def test_scripts_use_the_credit_that_expires_first(upload, capsys, flag) -> None:
    upload.api.post_upload_credits.return_value = _answer(
        _credit("late", days=9, ref=2), _credit("early", days=1, ref=3)
    )

    assert upload.run(flag) == 0

    upload.pay.assert_not_called()
    assert upload.used == f"0x{3:064x}"
    assert "1 more left after this one" in capsys.readouterr().err


def test_several_credits_are_counted_in_the_question(upload, answers, capsys) -> None:
    upload.api.post_upload_credits.return_value = _answer(
        _credit("late", days=9, ref=2), _credit("early", ref=3)
    )
    answers.append("y")
    assert upload.run() == 0
    assert (
        "You have 2 free upload credits. Use the one that expires first (from "
        "early v5, expires March 27, 2027)?" in capsys.readouterr().err
    )


def test_declining_pays_only_after_the_payment_question(upload, answers) -> None:
    upload.api.post_upload_credits.return_value = _answer(_credit())
    answers.extend(["what", "n", "n"])
    assert upload.run() == 2
    upload.pay.assert_not_called()
    assert upload.checks[-1].pay_without_credit is True

    answers.extend(["n", "y"])
    assert upload.run() == 0
    upload.pay.assert_called_once()


def test_no_credit_does_not_look(upload) -> None:
    assert upload.run("--no-credit", "--yes") == 0
    upload.api.post_upload_credits.assert_not_called()
    upload.pay.assert_called_once()
    assert upload.checks[0].pay_without_credit is True


def test_without_a_credit_the_normal_payment_is_unchanged(upload) -> None:
    upload.api.post_upload_credits.return_value = _answer(
        _credit(state="spent"), _credit(state="expired")
    )
    assert upload.run("--yes") == 0
    upload.pay.assert_called_once()
    # Platform still refuses to quote if it knows of a credit.
    assert upload.checks[0].pay_without_credit is False


def test_use_credit_never_pays(upload, capsys) -> None:
    assert upload.run("--use-credit", "--yes") == 1
    upload.pay.assert_not_called()
    upload.api.post_upload_check.assert_not_called()
    error = capsys.readouterr().err
    assert "no unused free upload credit" in error
    assert "belongs to the coldkey that made the original upload" in error


def test_nobody_to_answer_is_not_a_yes_to_paying(upload, monkeypatch, capsys) -> None:
    upload.api.post_upload_credits.return_value = _answer(_credit())
    monkeypatch.setattr("builtins.input", MagicMock(side_effect=EOFError))
    assert upload.run() == 2
    upload.pay.assert_not_called()
    assert "--use-credit" in capsys.readouterr().err


@pytest.mark.parametrize(
    "failure", [TransientApiError("down"), ApiResponseError("HTTP 404")]
)
class TestPlatformDoesNotAnswer:
    @pytest.mark.parametrize("flag", ["--yes", "--use-credit"])
    def test_a_script_stops(self, upload, capsys, failure, flag) -> None:
        upload.api.post_upload_credits.side_effect = failure
        assert upload.run(flag) == 1
        upload.pay.assert_not_called()
        upload.api.post_upload_check.assert_not_called()
        assert "Nothing was charged" in capsys.readouterr().err

    def test_a_person_is_asked(self, upload, answers, capsys, failure) -> None:
        upload.api.post_upload_credits.side_effect = failure
        answers.append("n")
        assert upload.run() == 2
        upload.pay.assert_not_called()
        assert "could not check if you have a free upload credit" in (
            capsys.readouterr().err
        )
        # The check itself can still refuse to quote a payment.
        assert upload.checks[-1].pay_without_credit is False
        answers.append("y")
        assert upload.run() == 0
        upload.pay.assert_called_once()


def test_a_short_outage_is_retried(upload) -> None:
    upload.api.post_upload_credits.side_effect = [
        TransientApiError("down"),
        _answer(_credit()),
    ]
    assert upload.run("--yes") == 0
    upload.pay.assert_not_called()


def test_a_lost_answer_repeats_the_same_upload_with_the_same_credit(
    upload, capsys
) -> None:
    upload.api.post_upload_credits.return_value = _answer(
        _credit(ref=1), _credit(days=3, ref=2)
    )
    upload.api.post_upload_agent.side_effect = TransientApiError("502")
    assert upload.run("--yes") == 1
    assert "Nothing was charged" in capsys.readouterr().err

    # The upload had arrived: Platform now lists only the other credit.
    upload.api.post_upload_agent.side_effect = upload._upload
    upload.api.post_upload_credits.return_value = _answer(_credit(days=3, ref=2))
    assert upload.run("--yes") == 0
    assert upload.used == f"0x{1:064x}"
    upload.pay.assert_not_called()

    # Confirmed, so the next upload starts from Platform's list again.
    assert upload.run("--yes") == 0
    assert upload.used == f"0x{2:064x}"


def test_a_changed_archive_does_not_reuse_the_saved_credit(upload) -> None:
    upload.api.post_upload_credits.return_value = _answer(_credit(ref=1))
    upload.api.post_upload_agent.side_effect = TransientApiError("502")
    assert upload.run("--yes") == 1
    upload.api.post_upload_agent.side_effect = upload._upload
    upload.api.post_upload_credits.return_value = _answer(_credit(days=3, ref=2))
    upload.sha = "ef" * 32
    assert upload.run("--yes") == 0
    assert upload.used == f"0x{2:064x}"


@pytest.mark.parametrize("stage", ["check", "upload"])
def test_a_credit_used_by_another_upload_never_turns_into_a_payment(
    upload, capsys, stage
) -> None:
    upload.api.post_upload_credits.return_value = _answer(_credit())
    if stage == "check":
        upload.api.post_upload_check.side_effect = PaymentReplayedError("already used")
    else:
        upload.api.post_upload_agent.side_effect = UploadAgentRejectedError(
            "already used"
        )
    assert upload.run("--yes", "--pay-again") == 1
    upload.pay.assert_not_called()
    assert "already used" in capsys.readouterr().err


def test_a_rejected_saved_payment_offers_the_credit_before_a_new_payment(
    upload,
) -> None:
    old = "0x" + "ee" * 32

    def check(body):
        if body.payment_block_hash == old:
            raise PaymentReplayedError("used")
        return upload._check(body)

    upload.api.post_upload_check.side_effect = check
    upload.api.post_upload_credits.return_value = _answer(_credit())
    flags = [
        "--payment-block-hash",
        old,
        "--payment-block-number",
        "7",
        "--payment-extrinsic-index",
        "0",
    ]
    assert upload.run("--yes", *flags) == 0
    upload.pay.assert_not_called()
    assert upload.used == f"0x{1:064x}"


def test_a_hotkey_registered_during_the_upload_still_gets_its_credit(upload) -> None:
    """Platform sees the new owner late: first 1101 twice, then the credit."""
    upload.api.post_upload_credits.side_effect = [
        _answer(registered=False, owner=False),
        _answer(_credit()),
    ]
    codes = [1101, 1101, 1107]
    upload.api.post_upload_check.side_effect = lambda body: (
        _refused(codes.pop(0)) if codes else upload._check(body)
    )
    with patch(f"{U}._register_hotkey", return_value=5):
        assert upload.run("--yes", "--register") == 0
    upload.pay.assert_not_called()
    assert upload.used == f"0x{1:064x}"


def test_a_credit_missed_by_a_failed_lookup_is_offered_when_platform_knows(
    upload, answers
) -> None:
    upload.api.post_upload_credits.side_effect = [
        ApiResponseError("HTTP 500"),
        _answer(_credit()),
    ]
    codes = [1107]
    upload.api.post_upload_check.side_effect = lambda body: (
        _refused(codes.pop(0)) if codes else upload._check(body)
    )
    answers.append("y")
    assert upload.run() == 0
    upload.pay.assert_not_called()
    assert upload.used == f"0x{1:064x}"


def test_platform_refusing_to_quote_never_ends_in_a_payment(upload, capsys) -> None:
    upload.api.post_upload_check.side_effect = lambda _body: _refused(1107)
    assert upload.run("--yes") == 1
    upload.pay.assert_not_called()
    assert "1107" in capsys.readouterr().err


class TestCreditsCommand:
    def _run(self, answer: UploadCreditsResponse) -> int:
        api = MagicMock()
        api.post_upload_credits.return_value = answer
        client = MagicMock()
        client.return_value.__enter__.return_value = api
        client.return_value.__exit__.return_value = False
        wallet = MagicMock()
        wallet.hotkey.sign.return_value = bytes(64)
        module = "ditto.miner_cli.commands.credits"
        with (
            patch(f"{module}.ApiClient", client),
            patch(
                f"{module}.load_wallet",
                return_value=(SimpleNamespace(hotkey_ss58=HOTKEY), wallet),
            ),
        ):
            return main(["credits", "--coldkey", "cold", "--hotkey", "hot"])

    def test_lists_credits_in_plain_words(self, capsys) -> None:
        answer = _answer(
            _credit(),
            _credit("old", state="expired", days=-100),
            _credit(
                "early",
                state="spent",
                used_by_agent_name="doctors",
                used_by_agent_version=6,
            ),
        )
        assert self._run(answer) == 0
        assert capsys.readouterr().out == (
            "You have 1 free upload credit:\n"
            "  - from doctors v5, expires March 27, 2027\n"
            "Run `ditto upload` as usual. It uses the credit that expires first.\n"
            "Earlier credits:\n"
            "  - from old v5, expired December 17, 2026\n"
            "  - from early v5, used for doctors v6\n"
        )

    def test_says_what_to_do_without_one(self, capsys) -> None:
        assert self._run(_answer()) == 0
        assert "use a hotkey of that coldkey" in capsys.readouterr().out
        assert self._run(_answer(_credit(), registered=False)) == 0
        assert "Register it, or use a registered hotkey" in capsys.readouterr().out
        assert self._run(_answer(registered=False, owner=False)) == 0
        assert "Register the hotkey" in capsys.readouterr().out
