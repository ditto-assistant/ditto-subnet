"""Unit coverage for the copy-review per-file source diff."""

from ditto.api_server.source_diff import (
    build_source_diff_manifest,
    unified_diff_for_file,
)


def _manifest_by_path(candidate: dict[str, str], reference: dict[str, str]) -> dict:
    manifest = build_source_diff_manifest(candidate, reference)
    return {entry["path"]: entry for entry in manifest["files"]} | {"_": manifest}


def test_renamed_identical_normalized_content_is_not_added_and_removed() -> None:
    # Copiers rename the stolen residual (whitycat.rs -> operating_rules.rs)
    # so exact-path pairing would otherwise report added + removed and hide
    # that the miner-authored file is still in the tarball.
    body = "fn stolen() {\n    1 + 1\n}\n"
    candidate = {"src/operating_rules.rs": body}
    reference = {"src/whitycat.rs": body}
    manifest = build_source_diff_manifest(candidate, reference)
    assert manifest["added_count"] == 0
    assert manifest["removed_count"] == 0
    assert manifest["renamed_count"] == 1
    assert len(manifest["files"]) == 1
    entry = manifest["files"][0]
    assert entry["status"] == "renamed"
    assert entry["path"] == "src/operating_rules.rs"
    assert entry["from_path"] == "src/whitycat.rs"
    assert entry["to_path"] == "src/operating_rules.rs"
    assert entry["normalized_identical"] is True
    assert entry["similarity"] == 1.0
    assert "src/whitycat.rs" not in {row["path"] for row in manifest["files"]}


def test_reformatted_rename_is_normalized_identical() -> None:
    reference = {"src/whitycat.rs": "fn f(x: i32) -> i32 {\n    x + 1  // add one\n}\n"}
    candidate = {
        "src/agent_policy.rs": (
            "fn f(x: i32) -> i32 {\n        x+1   /* incremented */\n}\n"
        )
    }
    manifest = build_source_diff_manifest(candidate, reference)
    entry = manifest["files"][0]
    assert entry["status"] == "renamed"
    assert entry["from_path"] == "src/whitycat.rs"
    assert entry["to_path"] == "src/agent_policy.rs"
    assert entry["normalized_identical"] is True
    assert manifest["added_count"] == 0
    assert manifest["removed_count"] == 0


def test_unified_diff_of_renamed_file_pairs_the_counterpart() -> None:
    body = "fn stolen() {\n    1 + 1\n}\n"
    candidate = {"src/operating_rules.rs": body}
    reference = {"src/whitycat.rs": body}
    detail = unified_diff_for_file("src/operating_rules.rs", candidate, reference)
    assert detail["candidate_present"] is True
    assert detail["reference_present"] is True
    assert detail["identical"] is True
    assert detail["from_path"] == "src/whitycat.rs"
    assert detail["to_path"] == "src/operating_rules.rs"
    assert detail["diff_lines"] == []


def test_unified_diff_body_is_bounded() -> None:
    reference = {"big.py": "\n".join(f"ref{i}" for i in range(5000)) + "\n"}
    candidate = {"big.py": "\n".join(f"cand{i}" for i in range(5000)) + "\n"}
    detail = unified_diff_for_file("big.py", candidate, reference, max_lines=100)
    assert detail["truncated"] is True
    assert len(detail["diff_lines"]) == 100
