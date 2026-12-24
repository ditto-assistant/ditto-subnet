"""Reject an entire privileged plan before routine CI changes any resource."""

import json
import sys


def requires_operator(resource):
    if resource["mode"] != "managed":
        return False
    kind = resource["type"]
    if not kind.startswith("google_"):
        return False
    if resource["change"]["actions"] in (["no-op"], ["read"]):
        return False
    return "_iam_" in kind or kind.startswith(("google_service_account", "google_iam_"))


def check(plan):
    if not str(plan["format_version"]).startswith("1.") or plan.get("errored"):
        raise ValueError("Expected a valid Terraform v1 JSON plan")
    # A targeted saved plan also reports complete=false. Check its exact actions.
    if plan.get("deferred_changes"):
        raise ValueError("Incomplete plan requires operator review")
    if any(requires_operator(item) for item in plan["resource_changes"]):
        raise ValueError(
            "IAM changes require an operator. See infra/docs/ci-bootstrap.md"
        )


if __name__ == "__main__":
    try:
        check(json.load(sys.stdin))
    except (ValueError, KeyError, TypeError) as exc:
        sys.exit(f"Refusing routine apply. {exc}")
