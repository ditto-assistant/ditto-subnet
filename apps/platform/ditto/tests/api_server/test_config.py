"""Unit tests for :mod:`ditto.api_server.config`."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ditto.api_models.inference_concurrency_settings import (
    MAX_CHAT_REQUEST_BUDGET,
    MAX_CHAT_TOKEN_BUDGET,
)
from ditto.api_server.config import check_config, parse_api_server_config_from_env
from ditto.api_server.errors import ApiServerConfigError
from ditto.api_server.validator_names import ValidatorNamesConfig
from ditto.tests.api_server.conftest import make_api_server_config


def _set_minimum_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the minimum env vars to make every sub-config parser succeed."""
    monkeypatch.setenv("POSTGRES_USER", "u")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p")
    monkeypatch.setenv("POSTGRES_DB", "d")
    monkeypatch.setenv("PYLON_OPEN_ACCESS_TOKEN", "test-pylon-token-at-least-32-chars")
    monkeypatch.setenv(
        "DITTO_UPLOAD_PAYMENT_ADDRESS",
        "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    )
    monkeypatch.setenv("STORAGE_ENDPOINT_URL", "http://minio:9000")
    monkeypatch.setenv("STORAGE_BUCKET", "ditto-agents")
    monkeypatch.setenv("STORAGE_ACCESS_KEY", "minio")
    monkeypatch.setenv("STORAGE_SECRET_KEY", "miniominio")
    monkeypatch.setenv(
        "SCREENER_HOTKEY",
        "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    )
    monkeypatch.setenv(
        "SCREENER_API_TOKEN", "test-screener-token-at-least-32-characters"
    )
    # Override unset by default; tested explicitly elsewhere.
    monkeypatch.delenv("TAO_PRICE_OVERRIDE_USD", raising=False)
    monkeypatch.delenv("DITTO_TAOSTATS_VALIDATOR_NAMES_URL", raising=False)
    monkeypatch.delenv("DITTO_TAOSTATS_API_KEY", raising=False)
    monkeypatch.delenv("DITTO_TARGON_API_KEY", raising=False)
    monkeypatch.delenv("DITTO_TARGON_API_KEY_FILE", raising=False)
    monkeypatch.delenv("DITTO_TARGON_PUBLIC_PLATFORM_URL", raising=False)
    monkeypatch.delenv("DITTO_TARGON_SUBMISSION_BUILDER_IMAGE", raising=False)
    monkeypatch.delenv("DITTO_TARGON_SMOKE_PROVISION_TIMEOUT_SECONDS", raising=False)


class TestParseApiServerConfigFromEnv:
    """Tests for the env-var builder."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("0", 0),
            ("7", 7),
        ],
    )
    def test_capacity_event_retention_accepts_zero_or_at_least_a_week(
        self, monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.setenv("SCREENER_CAPACITY_EVENT_RETENTION_DAYS", raw)

        config = parse_api_server_config_from_env(commit_hash="abc")

        assert config.screener_auth.capacity_event_retention_days == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "6",
            "thirty",
        ],
    )
    def test_capacity_event_retention_rejects_unsafe_values(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.setenv("SCREENER_CAPACITY_EVENT_RETENTION_DAYS", raw)

        with pytest.raises(ApiServerConfigError):
            parse_api_server_config_from_env(commit_hash="abc")

    @pytest.mark.parametrize(
        ("name", "raw"),
        [
            ("DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE", "-1"),
            ("DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE", "lots"),
            ("DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE", "-1"),
            ("DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE", "lots"),
        ],
    )
    def test_public_rate_limit_rejects_invalid_values(
        self, monkeypatch: pytest.MonkeyPatch, name: str, raw: str
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.setenv(name, raw)

        with pytest.raises(ApiServerConfigError):
            parse_api_server_config_from_env(commit_hash="abc")

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, 0),
            ("0", 0),
            ("30", 30),
        ],
    )
    def test_expensive_write_rate_limit_parses_non_negative_values(
        self, monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: int
    ) -> None:
        _set_minimum_env(monkeypatch)
        if raw is None:
            monkeypatch.delenv(
                "DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE", raising=False
            )
        else:
            monkeypatch.setenv("DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE", raw)

        config = parse_api_server_config_from_env(commit_hash="abc")

        assert config.expensive_write_rate_limit_per_minute == expected

    def test_public_read_admission_defaults_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.delenv("DITTO_PUBLIC_READ_MAX_IN_FLIGHT", raising=False)
        monkeypatch.delenv("DITTO_PUBLIC_READ_QUEUE_SECONDS", raising=False)

        config = parse_api_server_config_from_env(commit_hash="abc")

        assert config.public_read_max_in_flight == 8
        assert config.public_read_queue_seconds == 2.0

    @pytest.mark.parametrize(
        ("name", "raw"),
        [
            ("DITTO_PUBLIC_READ_MAX_IN_FLIGHT", "-1"),
            ("DITTO_PUBLIC_READ_MAX_IN_FLIGHT", "many"),
            ("DITTO_PUBLIC_READ_QUEUE_SECONDS", "-0.5"),
            ("DITTO_PUBLIC_READ_QUEUE_SECONDS", "31"),
            ("DITTO_PUBLIC_READ_QUEUE_SECONDS", "soon"),
        ],
    )
    def test_public_read_admission_rejects_invalid_values(
        self, monkeypatch: pytest.MonkeyPatch, name: str, raw: str
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.setenv(name, raw)

        with pytest.raises(ApiServerConfigError):
            parse_api_server_config_from_env(commit_hash="abc")

    @pytest.mark.parametrize(
        "raw",
        [
            "1048575",
            "lots",
        ],
    )
    def test_request_body_cap_rejects_invalid_values(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.setenv("DITTO_REQUEST_BODY_MAX_BYTES", raw)

        with pytest.raises(ApiServerConfigError):
            parse_api_server_config_from_env(commit_hash="abc")

    def test_missing_payment_address_raises(self, monkeypatch: pytest.MonkeyPatch):
        _set_minimum_env(monkeypatch)
        monkeypatch.delenv("DITTO_UPLOAD_PAYMENT_ADDRESS", raising=False)

        with pytest.raises(ApiServerConfigError, match="DITTO_UPLOAD_PAYMENT_ADDRESS"):
            parse_api_server_config_from_env(commit_hash="abc")

    @pytest.mark.parametrize(
        "bad",
        [
            "REPLACE_WITH_DITTO_SS58_ADDRESS",  # the .env.example placeholder
            "0OIl" * 12 + "1234567890ab",  # SS58 forbidden chars 0/O/I/l
        ],
    )
    def test_malformed_payment_address_raises(
        self, monkeypatch: pytest.MonkeyPatch, bad: str
    ):
        _set_minimum_env(monkeypatch)
        monkeypatch.setenv("DITTO_UPLOAD_PAYMENT_ADDRESS", bad)

        with pytest.raises(ApiServerConfigError, match="SS58"):
            parse_api_server_config_from_env(commit_hash="abc")


class TestCheckConfig:
    """Validation gates that the dataclass type system cannot enforce."""

    def test_unknown_inference_routing_mode_fails_closed(self):
        base = make_api_server_config()
        config = replace(
            base,
            inference_proxy=replace(base.inference_proxy, routing_mode="unscoped"),
        )
        with pytest.raises(ApiServerConfigError, match="ROUTING_MODE"):
            check_config(config)

    def test_port_out_of_range_raises(self):
        config = replace(make_api_server_config(), port=0)
        with pytest.raises(ApiServerConfigError, match="port out of range"):
            check_config(config)

    def test_negative_rate_limits_fail_check_config(self) -> None:
        base = make_api_server_config()
        with pytest.raises(
            ApiServerConfigError, match="DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE"
        ):
            check_config(replace(base, public_rate_limit_per_minute=-1))
        with pytest.raises(
            ApiServerConfigError, match="DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE"
        ):
            check_config(replace(base, expensive_write_rate_limit_per_minute=-1))

    @pytest.mark.parametrize(
        "version",
        [
            "latest",
            "v0.7.0",
        ],
    )
    def test_validator_minimum_requires_stable_version(self, version: str):
        from ditto.api_server import ValidatorCompatibilityConfig

        config = replace(
            make_api_server_config(),
            validator_compatibility=ValidatorCompatibilityConfig(
                minimum_software_version=version,
                minimum_protocol_version=4,
                heartbeat_max_age_seconds=300,
            ),
        )
        with pytest.raises(ApiServerConfigError, match="stable X.Y.Z"):
            check_config(config)

    def test_screener_auth_rejects_partial_config(self):
        from ditto.api_server import ScreenerAuthConfig

        config = replace(
            make_api_server_config(),
            screener_auth=ScreenerAuthConfig(
                hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
                api_token=None,
            ),
        )
        with pytest.raises(ApiServerConfigError, match="must be set together"):
            check_config(config)

    def test_legacy_bearer_defaults_on_and_parses_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_minimum_env(monkeypatch)
        monkeypatch.delenv("SCREENER_LEGACY_BEARER_ENABLED", raising=False)
        auth = parse_api_server_config_from_env(commit_hash="abc").screener_auth
        assert auth.legacy_bearer_enabled
        assert auth.legacy_bearer_accepted

        monkeypatch.setenv("SCREENER_LEGACY_BEARER_ENABLED", "false")
        monkeypatch.delenv("SCREENER_API_TOKEN")
        config = parse_api_server_config_from_env(commit_hash="abc")
        check_config(config)
        assert not config.screener_auth.legacy_bearer_enabled
        assert config.screener_auth.hotkey is not None

    def test_screener_auth_rejects_short_token(self):
        from ditto.api_server import ScreenerAuthConfig

        config = replace(
            make_api_server_config(),
            screener_auth=ScreenerAuthConfig(
                hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
                api_token="too-short",
            ),
        )
        with pytest.raises(ApiServerConfigError, match="at least 32"):
            check_config(config)

    def test_screener_capability_auth_config_parsing_and_validation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ditto.api_server import ScreenerAuthConfig

        _set_minimum_env(monkeypatch)
        monkeypatch.delenv("SCREENER_CAPABILITY_AUTH_MODE", raising=False)
        monkeypatch.delenv("SCREENER_CAPABILITY_SIGNING_KEY", raising=False)
        default_auth = parse_api_server_config_from_env(commit_hash="abc").screener_auth
        assert default_auth.capability_auth_mode == "compat"
        assert default_auth.capability_signing_key is None

        monkeypatch.setenv("SCREENER_CAPABILITY_AUTH_MODE", "invalid")
        with pytest.raises(ApiServerConfigError, match="SCREENER_CAPABILITY_AUTH_MODE"):
            parse_api_server_config_from_env(commit_hash="abc")

        monkeypatch.setenv("SCREENER_CAPABILITY_AUTH_MODE", "enforce")
        monkeypatch.setenv(
            "SCREENER_CAPABILITY_SIGNING_KEY",
            "capability-signing-key-at-least-32-chars",
        )
        enforced = parse_api_server_config_from_env(commit_hash="abc")
        check_config(enforced)
        assert enforced.screener_auth.capability_auth_mode == "enforce"
        assert (
            enforced.screener_auth.effective_capability_signing_key
            == "capability-signing-key-at-least-32-chars"
        )

        short_key_config = replace(
            make_api_server_config(),
            screener_auth=ScreenerAuthConfig(
                hotkey=None,
                api_token=None,
                capability_signing_key="too-short",
            ),
        )
        with pytest.raises(
            ApiServerConfigError, match="SCREENER_CAPABILITY_SIGNING_KEY"
        ):
            check_config(short_key_config)

        enforce_without_key = replace(
            make_api_server_config(),
            screener_auth=ScreenerAuthConfig(
                hotkey=None,
                api_token=None,
                capability_auth_mode="enforce",
                capability_signing_key=None,
                controller_api_token=None,
            ),
        )
        with pytest.raises(
            ApiServerConfigError, match="SCREENER_CAPABILITY_AUTH_MODE=enforce"
        ):
            check_config(enforce_without_key)

    def test_validator_names_accept_only_taostats_https(self):
        config = replace(
            make_api_server_config(),
            validator_names=ValidatorNamesConfig(
                url="https://api.taostats.io/api/dtao/validator/available/v1?netuid=118",
                api_key="free-api-key",
            ),
        )
        check_config(config)

        for url in (
            "http://api.taostats.io/api/dtao/validator/available/v1?netuid=118",
            "https://taostats.io/subnets/118/metagraph",
            "https://example.com/taostats",
            "https://api.taostats.io/api/price/latest/v1?netuid=118",
            "https://api.taostats.io/api/dtao/validator/available/v1?netuid=13",
            "https://api.taostats.io:8443/api/dtao/validator/available/v1?netuid=118",
        ):
            rejected = replace(
                config,
                validator_names=replace(config.validator_names, url=url),
            )
            with pytest.raises(ApiServerConfigError, match="documented"):
                check_config(rejected)

    @pytest.mark.parametrize(
        "names",
        [
            ValidatorNamesConfig(
                url="https://api.taostats.io/api/dtao/validator/available/v1?netuid=118"
            ),
            ValidatorNamesConfig(api_key="free-api-key"),
        ],
    )
    def test_validator_names_reject_partial_auth_config(
        self, names: ValidatorNamesConfig
    ) -> None:
        config = replace(make_api_server_config(), validator_names=names)

        with pytest.raises(ApiServerConfigError, match="must be set together"):
            check_config(config)

    @pytest.mark.parametrize(
        ("field", "value", "message"),
        [
            ("timeout_seconds", 5.1, "between 0.1 and 5"),
            ("refresh_seconds", 299, "at least the retry"),
        ],
    )
    def test_validator_name_cache_bounds(
        self, field: str, value: float, message: str
    ) -> None:
        names = ValidatorNamesConfig(
            url="https://api.taostats.io/api/dtao/validator/available/v1?netuid=118",
            api_key="free-api-key",
        )
        if field == "timeout_seconds":
            names = replace(names, timeout_seconds=value)
        elif field == "retry_seconds":
            names = replace(names, retry_seconds=int(value))
        elif field == "refresh_seconds":
            names = replace(names, refresh_seconds=int(value))
        else:
            names = replace(names, max_stale_seconds=int(value))
        config = replace(
            make_api_server_config(),
            validator_names=names,
        )

        with pytest.raises(ApiServerConfigError, match=message):
            check_config(config)

    @pytest.mark.parametrize("timeout", [0.0, 96.0, 120.0])
    def test_inference_timeout_rejects_values_above_relay_cap(
        self, timeout: float
    ) -> None:
        base = make_api_server_config()
        config = replace(
            base,
            inference_proxy=replace(base.inference_proxy, timeout_seconds=timeout),
        )
        with pytest.raises(ApiServerConfigError, match="between 1 and 95 seconds"):
            check_config(config)


class TestEfficiencyBonusConfig:
    """Env parsing + boot validation for the relative efficiency bonus."""

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"fold_enabled": True}, "enabled before"),
            ({"enabled": True, "cap": 0.11}, "0.10"),
            ({"enabled": True, "deep_cap": 0.04}, "cap <= deep_cap"),
            ({"enabled": True, "factor_alpha": 0.0}, "FACTOR_ALPHA"),
            ({"enabled": True, "minimum_factor": 0.0}, "MINIMUM_FACTOR"),
            ({"enabled": True, "maximum_factor": 0.99}, "MAXIMUM_FACTOR"),
            ({"enabled": True, "min_cohort": 1}, "at least 2"),
            (
                {"enabled": True, "cohort_size": 5, "min_cohort": 8},
                "at least the minimum cohort",
            ),
            ({"enabled": True, "epoch_hours": 0}, "at least 1"),
            ({"enabled": True, "quality_floor": 1.5}, "QUALITY_FLOOR"),
            ({"enabled": True, "memory_floor": -0.1}, "MEMORY_FLOOR"),
        ],
    )
    def test_invalid_combinations_fail_boot(
        self, overrides: dict, message: str
    ) -> None:
        from ditto.api_server.config import EfficiencyBonusConfig

        config = replace(
            make_api_server_config(),
            efficiency_bonus=EfficiencyBonusConfig(**overrides),
        )
        with pytest.raises(ApiServerConfigError, match=message):
            check_config(config)


class TestInferenceRequestBudgetBound:
    """The boot check and the operator board must agree on the ceiling.

    They are now the same constant by import rather than two copies of a
    literal. The failure this prevents is specific and nasty: a board write
    inside its own limit but above the boot check's would be accepted, served
    for as long as the process lived, and then refuse to boot on the next
    restart -- turning a settings change into a delayed outage.
    """

    def test_embedding_fallback_is_pinned_to_direct_perplexity(self):
        config = make_api_server_config()
        assert (
            config.inference_proxy.embedding_fallback_url
            == "https://api.perplexity.ai/v1/embeddings"
        )
        check_config(config)

    @pytest.mark.parametrize(
        "url",
        [
            "http://api.perplexity.ai/v1/embeddings",
            "https://evil.example/v1/embeddings",
            "https://api.perplexity.ai/v1/chat/completions",
        ],
    )
    def test_embedding_fallback_refuses_unreviewed_egress(self, url: str):
        config = make_api_server_config()
        proxy = replace(config.inference_proxy, embedding_fallback_url=url)
        with pytest.raises(ApiServerConfigError, match="Perplexity embeddings"):
            check_config(replace(config, inference_proxy=proxy))

    def test_the_boot_check_rejects_exactly_what_the_board_rejects(self):
        config = make_api_server_config()
        over = replace(
            config.inference_proxy, request_budget=MAX_CHAT_REQUEST_BUDGET + 1
        )
        with pytest.raises(ApiServerConfigError, match="safety bound"):
            check_config(replace(config, inference_proxy=over))

        at_bound = replace(
            config.inference_proxy, request_budget=MAX_CHAT_REQUEST_BUDGET
        )
        check_config(replace(config, inference_proxy=at_bound))

    def test_token_budget_boot_bound_matches_the_operator_board(self):
        config = make_api_server_config()
        over = replace(config.inference_proxy, token_budget=MAX_CHAT_TOKEN_BUDGET + 1)
        with pytest.raises(ApiServerConfigError, match="safety bound"):
            check_config(replace(config, inference_proxy=over))

        at_bound = replace(config.inference_proxy, token_budget=MAX_CHAT_TOKEN_BUDGET)
        check_config(replace(config, inference_proxy=at_bound))


def test_ditto_link_config_is_off_by_default_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_minimum_env(monkeypatch)
    for name in (
        "DITTO_LINK_ENABLED",
        "DITTO_LINK_CLIENT_ID",
        "DITTO_LINK_CLIENT_SECRET",
        "DITTO_LINK_REDIRECT_URL",
        "DITTO_LINK_SCOPES",
    ):
        monkeypatch.delenv(name, raising=False)
    config = parse_api_server_config_from_env("c")
    assert config.ditto_link.enabled is False
    # GitHub reuse needs Ditto's prerequisite API, so it is opted into.
    assert config.ditto_link.scopes == "openid email"
    monkeypatch.setenv("DITTO_LINK_SCOPES", "  ")
    assert parse_api_server_config_from_env("c").ditto_link.scopes == "openid email"
    check_config(config)

    monkeypatch.setenv("DITTO_LINK_ENABLED", "true")
    with pytest.raises(ApiServerConfigError, match="DITTO_LINK_CLIENT_ID"):
        check_config(parse_api_server_config_from_env("c"))

    monkeypatch.setenv("DITTO_LINK_CLIENT_ID", "dittobench")
    monkeypatch.setenv("DITTO_LINK_CLIENT_SECRET", "s")
    monkeypatch.setenv("DITTO_LINK_REDIRECT_URL", "http://insecure.example/cb")
    with pytest.raises(ApiServerConfigError, match="DITTO_LINK_REDIRECT_URL"):
        check_config(parse_api_server_config_from_env("c"))

    monkeypatch.setenv(
        "DITTO_LINK_REDIRECT_URL",
        "https://dittobench.ai/api/v1/miner-auth/ditto/callback",
    )
    monkeypatch.setenv("DITTO_LINK_ISSUER", "https://api.heyditto.ai/")
    config = parse_api_server_config_from_env("c")
    check_config(config)
    assert config.ditto_link.issuer == "https://api.heyditto.ai"
    assert config.ditto_link.client_id == "dittobench"
    assert config.ditto_link.return_url == "https://dittobench.ai/#/reviews"
    assert config.ditto_link.allow_spend_scope is False


def test_bounty_live_funding_defaults_off_and_validates_award_coldkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_minimum_env(monkeypatch)
    for name in (
        "DITTO_BOUNTY_LIVE_FUNDING_ENABLED",
        "DITTO_BOUNTY_AWARD_FUNDING_COLDKEY",
        "DITTO_LINK_ALLOW_SPEND_SCOPE",
    ):
        monkeypatch.delenv(name, raising=False)
    config = parse_api_server_config_from_env("c")
    assert config.bounty_live_funding_enabled is False
    assert config.bounty_award_funding_coldkey is None
    assert config.ditto_link.allow_spend_scope is False
    check_config(config)

    monkeypatch.setenv("DITTO_BOUNTY_AWARD_FUNDING_COLDKEY", "not-an-ss58")
    with pytest.raises(
        ApiServerConfigError, match="DITTO_BOUNTY_AWARD_FUNDING_COLDKEY"
    ):
        check_config(parse_api_server_config_from_env("c"))

    valid_ck = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
    monkeypatch.setenv("DITTO_BOUNTY_AWARD_FUNDING_COLDKEY", valid_ck)
    good = parse_api_server_config_from_env("c")
    check_config(good)
    assert good.bounty_award_funding_coldkey == valid_ck


def test_admin_auth_env_parsing_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_minimum_env(monkeypatch)
    for name in (
        "DITTO_ADMIN_API_TOKEN",
        "DITTO_ADMIN_LEGACY_BEARER_ENABLED",
        "DITTO_ADMIN_SIGNING_KEYS",
        "DITTO_ADMIN_SIGNING_KEY",
        "DITTO_ADMIN_SIGNING_KEY_ID",
        "DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS",
        "DITTO_ADMIN_OPERATOR_TOKENS",
        "DITTO_ADMIN_ALLOWED_CIDRS",
    ):
        monkeypatch.delenv(name, raising=False)

    defaults = parse_api_server_config_from_env("c")
    check_config(defaults)
    assert defaults.admin_legacy_bearer_enabled is True
    assert defaults.admin_signing_keys == {}
    assert defaults.admin_signed_token_max_ttl_seconds == 300
    assert defaults.admin_operator_tokens == ()
    assert defaults.admin_allowed_cidrs == ()

    # Valid signing keys, single key merge, operator tokens, CIDRs, legacy switch
    monkeypatch.setenv(
        "DITTO_ADMIN_SIGNING_KEYS",
        '{"v1":"' + "a" * 32 + '"}',
    )
    monkeypatch.setenv("DITTO_ADMIN_SIGNING_KEY", "b" * 32)
    monkeypatch.setenv("DITTO_ADMIN_SIGNING_KEY_ID", "v2")
    monkeypatch.setenv("DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS", "120")
    monkeypatch.setenv(
        "DITTO_ADMIN_OPERATOR_TOKENS",
        '[{"actor":"alice@heyditto.ai","token":"'
        + "c" * 32
        + '","expires_at":"2027-01-01T00:00:00Z"}]',
    )
    monkeypatch.setenv("DITTO_ADMIN_LEGACY_BEARER_ENABLED", "false")
    monkeypatch.setenv("DITTO_ADMIN_ALLOWED_CIDRS", "10.0.0.0/8, 2001:db8::/32")

    configured = parse_api_server_config_from_env("c")
    check_config(configured)
    assert configured.admin_signing_keys == {"v1": "a" * 32, "v2": "b" * 32}
    assert configured.admin_signed_token_max_ttl_seconds == 120
    assert configured.admin_legacy_bearer_enabled is False
    assert len(configured.admin_operator_tokens) == 1
    assert configured.admin_operator_tokens[0].actor == "alice@heyditto.ai"
    assert len(configured.admin_allowed_cidrs) == 2

    # Invalid CIDR raises ApiServerConfigError
    monkeypatch.setenv("DITTO_ADMIN_ALLOWED_CIDRS", "not-a-cidr")
    with pytest.raises(ApiServerConfigError, match="DITTO_ADMIN_ALLOWED_CIDRS"):
        parse_api_server_config_from_env("c")
    monkeypatch.delenv("DITTO_ADMIN_ALLOWED_CIDRS")

    # Short signing key raises ApiServerConfigError
    monkeypatch.setenv("DITTO_ADMIN_SIGNING_KEY", "short")
    with pytest.raises(ApiServerConfigError, match="DITTO_ADMIN_SIGNING_KEY"):
        parse_api_server_config_from_env("c")
    monkeypatch.setenv("DITTO_ADMIN_SIGNING_KEY", "b" * 32)

    # Conflicting single key + map key raises ApiServerConfigError
    monkeypatch.setenv("DITTO_ADMIN_SIGNING_KEY_ID", "v1")
    with pytest.raises(ApiServerConfigError, match="conflicts"):
        parse_api_server_config_from_env("c")
    monkeypatch.setenv("DITTO_ADMIN_SIGNING_KEY_ID", "v2")

    # Short operator token raises ApiServerConfigError
    monkeypatch.setenv(
        "DITTO_ADMIN_OPERATOR_TOKENS",
        '[{"actor":"alice@heyditto.ai","token":"short"}]',
    )
    with pytest.raises(ApiServerConfigError, match="DITTO_ADMIN_OPERATOR_TOKENS"):
        parse_api_server_config_from_env("c")

    # Naive expires_at raises ApiServerConfigError
    monkeypatch.setenv(
        "DITTO_ADMIN_OPERATOR_TOKENS",
        '[{"actor":"alice@heyditto.ai","token":"'
        + "d" * 32
        + '","expires_at":"2027-01-01T00:00:00"}]',
    )
    with pytest.raises(ApiServerConfigError, match="timezone"):
        parse_api_server_config_from_env("c")

    # Duplicate operator tokens fail check_config
    monkeypatch.setenv(
        "DITTO_ADMIN_OPERATOR_TOKENS",
        '[{"actor":"alice@heyditto.ai","token":"'
        + "e" * 32
        + '"},{"actor":"bob@heyditto.ai","token":"'
        + "e" * 32
        + '"}]',
    )
    with pytest.raises(ApiServerConfigError, match="duplicate"):
        check_config(parse_api_server_config_from_env("c"))
    monkeypatch.delenv("DITTO_ADMIN_OPERATOR_TOKENS")

    # Out-of-range signed token TTL fails check_config
    monkeypatch.setenv("DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS", "0")
    with pytest.raises(
        ApiServerConfigError, match="DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS"
    ):
        check_config(parse_api_server_config_from_env("c"))

    # Below 60s fails check_config when signing keys are configured (Backroom uses 60s)
    monkeypatch.setenv("DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS", "59")
    with pytest.raises(
        ApiServerConfigError, match="at least 60 when signed admin credentials"
    ):
        check_config(parse_api_server_config_from_env("c"))

    # Exactly 60s is accepted when signing keys are configured
    monkeypatch.setenv("DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS", "60")
    check_config(parse_api_server_config_from_env("c"))

    # Below 60s remains valid when no signing keys are configured
    monkeypatch.delenv("DITTO_ADMIN_SIGNING_KEYS")
    monkeypatch.delenv("DITTO_ADMIN_SIGNING_KEY")
    monkeypatch.setenv("DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS", "30")
    check_config(parse_api_server_config_from_env("c"))


def test_popi_operator_proof_mode_defaults_to_record_and_validates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_minimum_env(monkeypatch)
    name = "DITTO_POPI_OPERATOR_PROOF_MODE"
    monkeypatch.delenv(name, raising=False)
    parse = parse_api_server_config_from_env
    assert parse(commit_hash="test").popi_operator_proof_mode == "record"
    # A missing secret must not stop the whole API: only PoPI writes need it.
    monkeypatch.delenv("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", raising=False)
    monkeypatch.setenv(name, " Require ")
    required = parse(commit_hash="test")
    check_config(required)
    assert required.popi_operator_proof_mode == "require"
    monkeypatch.setenv(name, "off")
    with pytest.raises(ApiServerConfigError, match=name):
        parse(commit_hash="test")
    with pytest.raises(ApiServerConfigError, match=name):
        check_config(replace(required, popi_operator_proof_mode="off"))  # type: ignore[arg-type]


def test_transcript_auth_mode_defaults_to_enforce_and_validates_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_minimum_env(monkeypatch)
    monkeypatch.delenv("DITTO_TRANSCRIPT_AUTH_MODE", raising=False)
    default_cfg = parse_api_server_config_from_env("c")
    assert default_cfg.transcript_auth_mode == "enforce"
    check_config(default_cfg)

    monkeypatch.setenv("DITTO_TRANSCRIPT_AUTH_MODE", "  COMPAT ")
    compat_cfg = parse_api_server_config_from_env("c")
    assert compat_cfg.transcript_auth_mode == "compat"
    check_config(compat_cfg)

    monkeypatch.setenv("DITTO_TRANSCRIPT_AUTH_MODE", "off")
    with pytest.raises(ApiServerConfigError, match="DITTO_TRANSCRIPT_AUTH_MODE"):
        parse_api_server_config_from_env("c")

    with pytest.raises(ApiServerConfigError, match="DITTO_TRANSCRIPT_AUTH_MODE"):
        check_config(
            replace(make_api_server_config(), transcript_auth_mode="off")  # type: ignore[arg-type]
        )


def test_heartbeat_require_nonce_defaults_off_and_parses_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_minimum_env(monkeypatch)
    monkeypatch.delenv("DITTO_HEARTBEAT_REQUIRE_NONCE", raising=False)
    default_config = parse_api_server_config_from_env("c")
    assert default_config.heartbeat_require_nonce is False
    check_config(default_config)

    monkeypatch.setenv("DITTO_HEARTBEAT_REQUIRE_NONCE", "true")
    enforced_config = parse_api_server_config_from_env("c")
    assert enforced_config.heartbeat_require_nonce is True
    check_config(enforced_config)
