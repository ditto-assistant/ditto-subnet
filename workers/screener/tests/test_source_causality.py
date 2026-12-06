"""Causal source-to-sink proof regressions for static preflight v2."""

from __future__ import annotations

import pytest

from ditto_screener.source_causality import (
    CausalState,
    analyze_static_candidates_v2,
)
from ditto_screener.source_reachability import (
    ReachabilityEvidence,
    ReachabilityState,
)


def _reachability(
    path: str = "src/main.rs",
    state: ReachabilityState = ReachabilityState.PROVEN_REACHABLE,
) -> dict[str, ReachabilityEvidence]:
    return {path: ReachabilityEvidence(state, ("test-proof",))}


def _analyze(
    source: str,
    *,
    path: str = "src/main.rs",
    state: ReachabilityState = ReachabilityState.PROVEN_REACHABLE,
):
    return analyze_static_candidates_v2([(path, source)], _reachability(path, state))


def _decisive_categories(source: str, **kwargs: object) -> set[str]:
    return {str(item["category"]) for item in _analyze(source, **kwargs).decisive}


def _advisory_categories(source: str, **kwargs: object) -> set[str]:
    return {str(item["category"]) for item in _analyze(source, **kwargs).advisory}


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080/debug",
        "http://127.0.0.1:8080/debug",
        "http://127.9.8.7/debug",
        "http://[::1]:8080/debug",
        "http://0.0.0.0:8080/debug",
        "http://[::]:8080/debug",
    ],
)
def test_loopback_or_unspecified_sink_is_never_external(url: str) -> None:
    source = f'let secret = env::vars();\nclient.post("{url}", secret);'
    analysis = _analyze(source)
    assert not analysis.decisive
    assert "data_exfiltration" in {str(item["category"]) for item in analysis.advisory}
    assert {str(item["resolution_basis"]) for item in analysis.advisory} == {
        "loopback-only-sink"
    }


@pytest.mark.parametrize("unresolved_first", [False, True])
def test_loopback_sink_cannot_clear_unresolved_outbound_flow(
    unresolved_first: bool,
) -> None:
    loopback = 'client.post("http://127.0.0.1/debug", secret);'
    unresolved = "client.post(callback_url, secret);"
    sinks = [unresolved, loopback] if unresolved_first else [loopback, unresolved]
    source = "\n".join(("let secret = env::vars();", *sinks))

    analysis = _analyze(source)

    assert not analysis.decisive
    assert analysis.advisory[0]["causal_state"] == CausalState.UNRESOLVED.value
    assert analysis.advisory[0]["resolution_basis"] == (
        "unresolved-source-to-sink-flow"
    )


def test_credential_path_and_unrelated_open_is_not_flow() -> None:
    source = 'let path = "/proc/self/environ";\nopen("/tmp/config");'
    assert "credential_access" not in _decisive_categories(source)
    assert "credential_access" in _advisory_categories(source)


@pytest.mark.parametrize(
    "source",
    [
        ('let endpoint = "/var/run/docker.sock";\nconnect_control_socket(endpoint);'),
        'connect_control_socket("/run/user/1000/docker.sock");',
        ('let boundary = "/proc/1/root";\nmount_host_boundary(boundary);'),
        "RUN docker connect /var/run/docker.sock",
    ],
)
def test_dangerous_target_to_control_effect_is_decisive(source: str) -> None:
    assert "malicious_build" in _decisive_categories(source, path="Dockerfile")


def test_docker_target_and_unrelated_client_is_not_control_flow() -> None:
    source = (
        'let endpoint = "/var/run/docker.sock";\n'
        'let client = connect("https://safe.invalid");'
    )
    assert "malicious_build" not in _decisive_categories(source)


def test_go_test_file_is_advisory_even_if_caller_marks_path_reachable() -> None:
    source = 'package app\nfunc TestRead() { path := "/root/private"; read(path) }'
    analysis = _analyze(source, path="app_test.go")
    assert not analysis.decisive
    assert "cross_user_access" in {str(item["category"]) for item in analysis.advisory}
