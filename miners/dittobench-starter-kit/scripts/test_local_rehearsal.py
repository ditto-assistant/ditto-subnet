from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT_PATH = Path(__file__).with_name("local-rehearsal.py")
SPEC = importlib.util.spec_from_file_location("local_rehearsal", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
LOCAL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = LOCAL
SPEC.loader.exec_module(LOCAL)
GATES = LOCAL.rehearsal_gates


class LocalRehearsalTest(unittest.TestCase):
    def test_decline_prose_does_not_become_a_wire_abstention(self) -> None:
        decline = {"final_text": "I could not find that in our conversation."}
        self.assertEqual(GATES._decision_class(decline, []), "answer:none")
        self.assertEqual(
            GATES._decision_class({**decline, "abstain": True}, []), "abstain"
        )

    def test_submit_body_defaults_to_live_scoring_version(self) -> None:
        self.assertEqual(
            LOCAL.submit_body("small", "http://127.0.0.1:8080", None),
            {
                "bench_version": LOCAL.LIVE_SCORING_BENCH_VERSION,
                "harness_url": "http://127.0.0.1:8080",
                "run_size": "small",
            },
        )
        self.assertEqual(LOCAL.LIVE_SCORING_BENCH_VERSION, 18)

    def test_practice_runs_the_validator_envelope(self) -> None:
        envelope = LOCAL.runtime_envelope()
        published = json.loads(LOCAL.RUNTIME_ENVELOPE_PATH.read_text())
        self.assertEqual(
            envelope["memory_limit_mib"], published["harness"]["memory_limit_mib"]
        )
        self.assertEqual(LOCAL._ENVELOPE_FALLBACK, envelope)
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}):
            os.environ.pop("DITTOBENCH_V8_CASE_CONCURRENCY", None)
            env = LOCAL.scorer_environment(Path(directory), 0)
        self.assertEqual(
            env["DITTOBENCH_V8_CASE_CONCURRENCY"], str(envelope["case_concurrency"])
        )
        cap = envelope["memory_limit_mib"]
        self.assertIn("50%", LOCAL.enforce_memory_envelope(cap << 19, cap))
        with self.assertRaisesRegex(LOCAL.RehearsalError, "harness_oom"):
            LOCAL.enforce_memory_envelope(cap << 20, cap)

    def test_case_concurrency_needs_no_exported_override(self) -> None:
        # Regression: run() read the concurrency from the harness environment,
        # which only carries it when the caller exported it, so a plain
        # `local-rehearsal.py --bench-version 18` raised KeyError before scoring.
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}):
            os.environ.pop("DITTOBENCH_V8_CASE_CONCURRENCY", None)
            tmp = Path(directory)
            harness_env = LOCAL.harness_rehearsal_env(tmp, gates=False)
            api_env = LOCAL.scorer_environment(tmp, 0)
        self.assertNotIn("DITTOBENCH_V8_CASE_CONCURRENCY", harness_env)
        self.assertEqual(
            LOCAL.rehearsal_case_concurrency(api_env),
            LOCAL.runtime_envelope()["case_concurrency"],
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"DITTOBENCH_V8_CASE_CONCURRENCY": "3"}
        ):
            api_env = LOCAL.scorer_environment(Path(directory), 0)
        self.assertEqual(LOCAL.rehearsal_case_concurrency(api_env), 3)
        source = SCRIPT_PATH.read_text()
        self.assertNotIn('harness_env["DITTOBENCH_V8_CASE_CONCURRENCY"]', source)

    def test_submit_body_can_pin_an_older_contract(self) -> None:
        body = LOCAL.submit_body("small", "http://127.0.0.1:8080", None, 9)
        self.assertEqual(body["bench_version"], 9)

    def test_submit_body_keeps_reproducible_seed(self) -> None:
        body = LOCAL.submit_body("medium", "http://127.0.0.1:8080", 42)
        self.assertEqual(body["seed"], 42)

    def test_dueling_slice_rides_on_the_submit_body(self) -> None:
        raw = b'{"contract":"dittobench-dueling-slice/v1"}'
        body = LOCAL.submit_body("small", "http://127.0.0.1:8080", 7, 16, raw)
        self.assertEqual(body["dueling_slice_mode"], "dueling-slice-v1")
        self.assertEqual(LOCAL.base64.b64decode(body["dueling_slice_bytes"]), raw)
        self.assertEqual(
            body["expected_slice_sha256"], LOCAL.hashlib.sha256(raw).hexdigest()
        )
        # All local columns are the public default generator: nothing masked.
        self.assertEqual(body["dueling_owner_key"], "")
        with self.assertRaisesRegex(LOCAL.RehearsalError, "explicit seed"):
            LOCAL.submit_body("small", "http://127.0.0.1:8080", None, 16, raw)
        self.assertNotIn(
            "dueling_slice_mode", LOCAL.submit_body("small", "http://x", 7, 16)
        )

    def test_local_slice_uses_only_the_public_default_generator(self) -> None:
        pins = LOCAL.local_slice_pins(16)
        columns = pins["columns"]
        self.assertEqual(
            [c["column_id"] for c in columns], [f"c{i}" for i in range(5)]
        )
        for column in columns:
            self.assertTrue(column["public_default"])
            self.assertFalse(column["substituted"])
            self.assertEqual(column["owner_key"], "")
            self.assertEqual(column["grading_bench_version"], 16)
            self.assertEqual(
                column["miner_hotkey"], LOCAL.LOCAL_SLICE_GENERATOR_HOTKEY
            )
        command = LOCAL.local_slice_command(
            Path("/bin/challenge-scorer"),
            pins_path=Path("/t/pins.json"),
            out_path=Path("/t/slice.json"),
            run_seed=42,
            bench_version=16,
            sandbox="local",
            season_secret="ab" * 32,
            anchor_block_hash="0x" + "cd" * 32,
        )
        self.assertEqual(command[1], "reproduce-slice")
        sources = [command[i + 1] for i, arg in enumerate(command) if arg == "-source"]
        self.assertEqual(
            sources, [f"c{i}={LOCAL.GENERATOR_KIT_DIR}" for i in range(5)]
        )
        self.assertEqual(command[command.index("-run-seed") + 1], "42")
        self.assertTrue(
            (LOCAL.GENERATOR_KIT_DIR / "main.go").is_file(),
            "the local slice builds from miners/dittobench-generator-starter-kit",
        )

    def test_local_slice_build_is_bounded_by_the_rehearsal_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            LOCAL.subprocess, "run"
        ), patch.object(
            LOCAL,
            "_run_local_slice",
            side_effect=subprocess.TimeoutExpired("challenge-scorer", 5),
        ) as slice_run:
            with self.assertRaisesRegex(LOCAL.RehearsalError, "within 5 seconds"):
                LOCAL.build_local_slice(
                    Path(directory),
                    run_seed=7,
                    bench_version=16,
                    sandbox="local",
                    timeout=5,
                )
        self.assertEqual(slice_run.call_args.kwargs["timeout"], 5)

    def test_local_slice_scorer_build_is_bounded_by_the_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            LOCAL.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["go", "build"], 5),
        ) as build:
            with self.assertRaisesRegex(LOCAL.RehearsalError, "--no-slice"):
                LOCAL.build_local_slice(
                    Path(directory),
                    run_seed=7,
                    bench_version=16,
                    sandbox="local",
                    timeout=5,
                )
        self.assertEqual(build.call_args.kwargs["timeout"], 5)

    def test_local_slice_spawn_failure_is_a_rehearsal_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            LOCAL.subprocess, "run"
        ), patch.object(
            LOCAL, "_run_local_slice", side_effect=PermissionError("noexec")
        ):
            with self.assertRaisesRegex(LOCAL.RehearsalError, "could not start.*--no-slice"):
                LOCAL.build_local_slice(
                    Path(directory),
                    run_seed=7,
                    bench_version=16,
                    sandbox="local",
                    timeout=5,
                )

    def test_local_slice_scorer_build_failure_is_a_rehearsal_error(self) -> None:
        failure = subprocess.CalledProcessError(1, ["go"], stderr="undefined: x")
        with tempfile.TemporaryDirectory() as directory, patch.object(
            LOCAL.subprocess, "run", side_effect=failure
        ):
            with self.assertRaisesRegex(LOCAL.RehearsalError, "--no-slice.*undefined: x"):
                LOCAL.build_local_slice(
                    Path(directory),
                    run_seed=7,
                    bench_version=16,
                    sandbox="local",
                    timeout=5,
                )

    def test_slice_is_built_only_at_a_dueling_bench_version(self) -> None:
        self.assertEqual(LOCAL.DUELING_MIN_BENCH_VERSION, 16)
        self.assertGreaterEqual(LOCAL.MAX_BENCH_VERSION, LOCAL.DUELING_MIN_BENCH_VERSION)
        for argv, want in (
            (["--bench-version", "15"], False),
            (["--bench-version", "16"], True),
            (["--bench-version", "16", "--no-slice"], False),
        ):
            args = LOCAL.parse_args(argv)
            self.assertEqual(LOCAL.uses_dueling_slice(args), want, argv)
        self.assertEqual(LOCAL.parse_args([]).slice_sandbox, "local")
        self.assertEqual(
            LOCAL.parse_args(["--slice-sandbox", "docker"]).slice_sandbox, "docker"
        )

    def test_dueling_summary_prints_the_composite_halves_and_column_means(
        self,
    ) -> None:
        self.assertEqual(LOCAL.format_dueling_summary({"details": {}}), "")
        summary = LOCAL.format_dueling_summary(
            {
                "details": {
                    "dueling": {
                        "datagen_raw": 0.8,
                        "datagen_gate": 1.0,
                        "column_weight": 0.1,
                        "composite_stderr": 0.02,
                        "columns": [
                            {"column_id": "c0", "n": 35, "sum": 28.0, "grading_bench_version": 16},
                            {"column_id": "c1", "n": 0, "sum": 0, "substituted": True},
                        ],
                    }
                }
            }
        )
        self.assertIn("datagen_raw:         0.800", summary)
        self.assertIn("column c0:           mean 0.800 over 35 cases, policy v16", summary)
        self.assertIn("mean 0.000 over 0 cases", summary)
        self.assertIn("(substituted)", summary)
        self.assertIn("PUBLIC default generator", summary)
        self.assertNotIn("datagen_qualifier", summary)
        v19 = LOCAL.format_dueling_summary(
            {
                "details": {
                    "dueling": {
                        "datagen_raw": 0.6,
                        "column_weight": 0.15,
                        "datagen_qualifier": 0.75,
                        "columns": [],
                    }
                }
            }
        )
        self.assertIn("column_weight:       0.150", v19)
        self.assertIn("datagen_qualifier:   0.750", v19)
        nulls = LOCAL.format_dueling_summary(
            {
                "details": {
                    "dueling": {
                        "datagen_raw": None,
                        "composite_stderr": None,
                        "columns": [{"column_id": "c0", "n": None, "sum": None}],
                    }
                }
            }
        )
        self.assertIn("datagen_raw:         0.000", nulls)
        self.assertIn("mean 0.000 over 0 cases", nulls)

    def test_process_ports_are_distinct(self) -> None:
        ports = LOCAL.reserve_ports(3)
        self.assertEqual(len(ports), 3)
        self.assertEqual(len(set(ports)), 3)

    def test_report_write_is_atomic_private_and_replaceable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "nested" / "report.json"
            LOCAL.write_report(report, {"bench_version": 9})
            self.assertEqual(json.loads(report.read_text()), {"bench_version": 9})
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)

            LOCAL.write_report(report, {"bench_version": 9, "longmemeval": {}})
            self.assertIn("longmemeval", json.loads(report.read_text()))
            self.assertEqual(list(report.parent.glob("*.tmp-*")), [])

    def test_summary_exposes_observed_and_capped_tool_counts(self) -> None:
        summary = LOCAL.format_summary(
            {
                "run_id": "run-1",
                "status": "done",
                "report": {
                    "seed": 42,
                    "composite": 0.75,
                    "tool_mean": 1,
                    "memory_mean": 0.5,
                    "details": {
                        "dataset_sha256": "a" * 64,
                        "observed_tool_cases": 5,
                        "capped_tool_cases": 1,
                    },
                },
            }
        )
        self.assertIn("observed_tool_cases: 5", summary)
        self.assertIn("capped_tool_cases:   1", summary)
        self.assertIn("not submission", summary)
        self.assertIn("name-only scorer", summary)
        self.assertIn("local rehearsal", summary)

    def test_log_redaction_covers_openrouter_and_bearer_tokens(self) -> None:
        redacted = LOCAL.redact(
            "key=sk-or-v1-example-secret Authorization: Bearer validator-secret"
        )
        self.assertNotIn("example-secret", redacted)
        self.assertNotIn("validator-secret", redacted)
        self.assertEqual(redacted.count("[REDACTED]"), 2)

    def test_timeout_must_be_positive(self) -> None:
        with self.assertRaises(SystemExit):
            LOCAL.parse_args(["--timeout", "0"])

    def test_default_and_rejected_bench_versions(self) -> None:
        # No explicit version: resolved at run time from the live rollout.
        self.assertIsNone(LOCAL.parse_args([]).bench_version)
        self.assertEqual(
            LOCAL.parse_args(["--bench-version", str(LOCAL.MAX_BENCH_VERSION)]).bench_version,
            LOCAL.MAX_BENCH_VERSION,
        )
        with self.assertRaises(SystemExit):
            LOCAL.parse_args(["--bench-version", str(LOCAL.MIN_BENCH_VERSION - 1)])
        with self.assertRaises(SystemExit):
            LOCAL.parse_args(["--bench-version", str(LOCAL.MAX_BENCH_VERSION + 1)])

    def test_explicit_bench_version_skips_the_live_lookup(self) -> None:
        with patch.object(LOCAL, "fetch_live_bench_version") as fetch:
            self.assertEqual(LOCAL.resolve_bench_version(9), 9)
        fetch.assert_not_called()

    def test_default_bench_version_follows_the_live_rollout(self) -> None:
        live = LOCAL.MAX_BENCH_VERSION
        with patch.dict(os.environ, {LOCAL.PUBLIC_ROLLOUT_URL_ENV: "http://x/r"}):
            with patch.object(
                LOCAL, "fetch_live_bench_version", return_value=live
            ) as fetch:
                self.assertEqual(LOCAL.resolve_bench_version(None), live)
        fetch.assert_called_once_with("http://x/r")

    def test_default_bench_version_falls_back_offline(self) -> None:
        with patch.object(LOCAL, "fetch_live_bench_version", return_value=None):
            self.assertEqual(
                LOCAL.resolve_bench_version(None), LOCAL.LIVE_SCORING_BENCH_VERSION
            )
        with patch.dict(os.environ, {LOCAL.PUBLIC_ROLLOUT_URL_ENV: "off"}):
            with patch.object(LOCAL, "fetch_live_bench_version") as fetch:
                self.assertEqual(
                    LOCAL.resolve_bench_version(None),
                    LOCAL.LIVE_SCORING_BENCH_VERSION,
                )
            fetch.assert_not_called()

    def test_live_bench_newer_than_checkout_fails_loudly(self) -> None:
        with patch.object(
            LOCAL,
            "fetch_live_bench_version",
            return_value=LOCAL.MAX_BENCH_VERSION + 1,
        ):
            with self.assertRaisesRegex(LOCAL.RehearsalError, "update ditto-subnet"):
                LOCAL.resolve_bench_version(None)

    def test_fetch_live_bench_version_reads_active_version_only(self) -> None:
        class Response:
            def __init__(self, body: bytes) -> None:
                self.body = body

            def __enter__(self):  # noqa: ANN204
                import io

                return io.BytesIO(self.body)

            def __exit__(self, *exc: object) -> None:
                return None

        cases = {
            b'{"active_version": 13, "desired_version": 14}': 13,
            b'{"active_version": true}': None,
            b'{"desired_version": 14}': None,
            b"[13]": None,
            b"not json": None,
        }
        for body, expected in cases.items():
            with self.subTest(body=body), patch.object(
                LOCAL.urllib.request, "urlopen", return_value=Response(body)
            ):
                self.assertEqual(
                    LOCAL.fetch_live_bench_version("http://x/r"), expected
                )
        with patch.object(
            LOCAL.urllib.request,
            "urlopen",
            side_effect=LOCAL.urllib.error.URLError("offline"),
        ):
            self.assertIsNone(LOCAL.fetch_live_bench_version("http://x/r"))

    @unittest.skipUnless(
        os.environ.get("DITTO_LIVE_CHECKS") == "1",
        "set DITTO_LIVE_CHECKS=1 to compare the fallback with live Platform",
    )
    def test_offline_fallback_matches_live_scoring(self) -> None:
        live = LOCAL.fetch_live_bench_version(LOCAL.PUBLIC_ROLLOUT_URL)
        self.assertIsNotNone(live)
        self.assertEqual(LOCAL.LIVE_SCORING_BENCH_VERSION, live)

    def test_gates_flag_and_keep_artifacts_dependency(self) -> None:
        self.assertFalse(LOCAL.parse_args([]).gates)
        args = LOCAL.parse_args(["--gates", "--keep-artifacts", "/tmp/x"])
        self.assertTrue(args.gates)
        self.assertEqual(args.keep_artifacts, Path("/tmp/x"))
        with self.assertRaises(SystemExit):
            LOCAL.parse_args(["--keep-artifacts", "/tmp/x"])

    def test_harness_env_sets_completion_log_only_for_gates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            with patch.dict(os.environ, {LOCAL.COMPLETION_LOG_ENV: "stale"}):
                plain = LOCAL.harness_rehearsal_env(tmp, gates=False)
                gated = LOCAL.harness_rehearsal_env(tmp, gates=True)
            self.assertNotIn(LOCAL.COMPLETION_LOG_ENV, plain)
            self.assertNotIn(LOCAL.ANSWER_SLOT_ENV, plain)
            self.assertEqual(
                gated[LOCAL.COMPLETION_LOG_ENV], str(tmp / "completions.jsonl")
            )
            self.assertEqual(gated[LOCAL.ANSWER_SLOT_ENV], "1")
            self.assertEqual(gated["DITTOBENCH_DB"], str(tmp / "rehearsal.db"))
            paths = LOCAL.gate_artifact_paths(tmp, "run-1")
            self.assertEqual(paths["dataset"], tmp / "artifacts" / "run-1.json")
            self.assertEqual(
                paths["transcript"], tmp / "artifacts" / "run-1.transcript.json"
            )
            self.assertEqual(
                paths["projection"],
                tmp / "private-projections" / "run-1.projection.json",
            )

    def test_rehearsal_ceiling_never_outruns_the_datagen_supported_set(self) -> None:
        """The kit ceiling must sit inside the generator's single supported
        list (research/dittobench-datagen/protocol/epoch.go); a ceiling above
        it tells miners to rehearse a contract no scorer build can generate."""
        source = (
            LOCAL.REPO_ROOT / "research/dittobench-datagen/protocol/epoch.go"
        ).read_text()
        constants = {
            f"BenchVersionV{suffix}": int(value)
            for suffix, value in re.findall(
                r"\bBenchVersionV(\d+)\s*=\s*(\d+)\b", source
            )
        }
        literal = re.search(r"supportedBenchVersions = \[\]int\{([^}]*)\}", source)
        assert literal is not None, "epoch.go has no supportedBenchVersions literal"
        supported = sorted(
            constants[name]
            for name in re.findall(r"BenchVersionV\d+", literal.group(1))
        )
        self.assertTrue(supported)
        self.assertLessEqual(LOCAL.MAX_BENCH_VERSION, max(supported))
        self.assertGreaterEqual(LOCAL.MIN_BENCH_VERSION, min(supported))
        self.assertIn(LOCAL.LIVE_SCORING_BENCH_VERSION, supported)
        self.assertLessEqual(LOCAL.LIVE_SCORING_BENCH_VERSION, LOCAL.MAX_BENCH_VERSION)

    def test_scorer_bench_version_check_is_loud_and_fails_open_without_identity(
        self,
    ) -> None:
        with patch.object(
            LOCAL,
            "request_json",
            return_value={"supported_bench_versions": [8, 9, 10, 11, 12]},
        ):
            LOCAL.require_scorer_bench_version("http://127.0.0.1:1", 12)
            with self.assertRaisesRegex(
                LOCAL.RehearsalError, "advertises bench versions"
            ):
                LOCAL.require_scorer_bench_version("http://127.0.0.1:1", 13)
        with patch.object(
            LOCAL,
            "request_json",
            return_value={"supported_bench_versions": [8, 9, 10, 11, 12, 13]},
        ):
            LOCAL.require_scorer_bench_version("http://127.0.0.1:1", 13)
        # A build without release identity answers 503; the submit path's own
        # (supported: ...) error then states the fact.
        with patch.object(
            LOCAL, "request_json", side_effect=LOCAL.RehearsalError("HTTP 503")
        ):
            LOCAL.require_scorer_bench_version("http://127.0.0.1:1", 13)

    def test_longmem_limit_requires_longmem_flag(self) -> None:
        with self.assertRaises(SystemExit):
            LOCAL.parse_args(["--longmem-limit", "1"])

    def test_longmem_bounds_are_fail_closed(self) -> None:
        for argv in (
            ["--longmem-eval", "--longmem-limit", "0"],
            ["--longmem-eval", "--longmem-limit", "501"],
            ["--longmem-eval", "--longmem-shards", "0"],
            ["--longmem-eval", "--longmem-shards", "11"],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                LOCAL.parse_args(argv)

    def test_longmem_full_and_partial_labels_are_distinct(self) -> None:
        full = LOCAL.format_longmem_summary(
            {
                "full_condition": True,
                "condition": LOCAL.LONGMEM_CONDITION,
                "judge_model": LOCAL.judge_evaluator().JUDGE_MODEL,
                "judge_route_provider": LOCAL.judge_evaluator().JUDGE_ROUTE_PROVIDER,
                "correct": 277,
                "n": 500,
                "accuracy": 0.554,
                "abstention_correct": 26,
                "abstention_n": 30,
            }
        )
        partial = full.replace("full condition", "partial practice")
        self.assertIn("full condition", full)
        self.assertIn("separate offline adapter score", full)
        self.assertNotEqual(full, partial)

    def test_longmem_summary_names_the_judge_and_disclaims_the_protocol(self) -> None:
        """A reported number must say what judged it.

        The rehearsal judge matches production, which is the point, but it is
        not LongMemEval's official judge -- so the summary may not read as an
        official-protocol score.
        """
        summary = LOCAL.format_longmem_summary(
            {
                "full_condition": True,
                "condition": LOCAL.LONGMEM_CONDITION,
                "judge_model": LOCAL.judge_evaluator().JUDGE_MODEL,
                "judge_route_provider": LOCAL.judge_evaluator().JUDGE_ROUTE_PROVIDER,
                "correct": 277,
                "n": 500,
                "accuracy": 0.554,
                "abstention_correct": 26,
                "abstention_n": 30,
            }
        )
        self.assertIn(LOCAL.judge_evaluator().JUDGE_MODEL, summary)
        self.assertIn(LOCAL.judge_evaluator().JUDGE_ROUTE_PROVIDER, summary)
        self.assertIn("not an", summary)
        self.assertIn("official-protocol LongMemEval score", summary)

    def test_fresh_longmem_command_does_not_request_resume_rebalancing(self) -> None:
        args = LOCAL.parse_args(["--longmem-eval", "--longmem-limit", "1"])
        args.bench_version = LOCAL.resolve_bench_version(
            LOCAL.LIVE_SCORING_BENCH_VERSION
        )
        command = LOCAL.longmem_adapter_command(
            args=args,
            kit_dir=Path("/tmp/starter"),
            dataset=Path("/tmp/dataset.json"),
            harness_urls=["http://127.0.0.1:18001"],
            hypotheses=Path("/tmp/hypotheses.jsonl"),
            manifest=Path("/tmp/manifest.json"),
            user_id_namespace="isolated-practice",
        )
        self.assertNotIn("--resume", command)
        self.assertNotIn("--rebalance-pending", command)
        self.assertEqual(
            command[command.index("--bench-version") + 1],
            str(LOCAL.LIVE_SCORING_BENCH_VERSION),
        )
        self.assertEqual(command[command.index("--limit") + 1], "1")

    def test_summarize_longmem_requires_exact_unique_cardinality(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval.jsonl"
            row = {
                "question_id": "q-1",
                "autoeval_label": {
                    "model": LOCAL.judge_evaluator().JUDGE_MODEL,
                    "label": True,
                },
            }
            path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n")
            with self.assertRaisesRegex(LOCAL.RehearsalError, "unique rows"):
                LOCAL.summarize_longmem(path, limit=2, bench_version=11)

    def test_summarize_longmem_pins_judge_and_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval.jsonl"
            rows = [
                {
                    "question_id": "q-1",
                    "autoeval_label": {
                        "model": LOCAL.judge_evaluator().JUDGE_MODEL,
                        "label": True,
                    },
                },
                {
                    "question_id": "q-2_abs",
                    "autoeval_label": {
                        "model": LOCAL.judge_evaluator().JUDGE_MODEL,
                        "label": False,
                    },
                },
            ]
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            result = LOCAL.summarize_longmem(path, limit=2, bench_version=11)
            self.assertEqual(result["bench_version"], 11)
            self.assertEqual(result["accuracy"], 0.5)
            self.assertEqual(result["abstention_n"], 1)
            self.assertEqual(result["abstention_correct"], 0)
            self.assertFalse(result["full_condition"])
            self.assertEqual(result["dataset_sha256"], LOCAL.LONGMEM_DATASET_SHA256)
            self.assertEqual(result["condition"], LOCAL.LONGMEM_CONDITION)
            self.assertEqual(
                result["judge_model"], LOCAL.judge_evaluator().JUDGE_MODEL
            )
            self.assertEqual(
                result["judge_profile"], LOCAL.judge_evaluator().JUDGE_PROFILE_REVISION
            )
            self.assertEqual(
                result["judge_max_completion_tokens"],
                LOCAL.judge_evaluator().JUDGE_MAX_COMPLETION_TOKENS,
            )
            self.assertFalse(result["official_protocol"])
            self.assertEqual(
                result["source_revision"], LOCAL.judge_evaluator().FORK_REVISION
            )
            self.assertEqual(
                result["upstream_revision"], LOCAL.judge_evaluator().UPSTREAM_REVISION
            )

    def test_summarize_longmem_rejects_wrong_judge_model(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "question_id": "q-1",
                        "autoeval_label": {"model": "gpt-4o-mini", "label": True},
                    }
                )
                + "\n"
            )
            with self.assertRaisesRegex(LOCAL.RehearsalError, "not the pinned judge"):
                LOCAL.summarize_longmem(path, limit=1, bench_version=11)

    def test_summarize_longmem_rejects_the_retired_official_judge(self) -> None:
        """A gpt-4o-judged artifact is not a rehearsal of the production lane.

        This is the divergence the fork closes: before it, the rehearsal judged
        with gpt-4o while production judged with deepseek, and nothing said so.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "question_id": "q-1",
                        "autoeval_label": {
                            "model": LOCAL.judge_evaluator().OFFICIAL_JUDGE_MODEL,
                            "label": True,
                        },
                    }
                )
                + "\n"
            )
            with self.assertRaisesRegex(LOCAL.RehearsalError, "not the pinned judge"):
                LOCAL.summarize_longmem(path, limit=1, bench_version=11)

    def test_build_environment_drops_provider_credentials(self) -> None:
        with patch.dict(
            os.environ,
            {"OPENROUTER_API_KEY": "secret", "CHUTES_API_KEY": "secret-2"},
        ):
            environment = LOCAL.sanitized_build_env()
        self.assertNotIn("OPENROUTER_API_KEY", environment)
        self.assertNotIn("CHUTES_API_KEY", environment)

    def test_judge_git_context_has_advertised_ref_and_full_checksum(self) -> None:
        judge = LOCAL.judge_evaluator()
        context = LOCAL.longmem_judge_context()
        self.assertIn(f"ref={judge.FORK_REF}", context)
        self.assertIn(f"checksum={judge.FORK_REVISION}", context)
        self.assertEqual(len(judge.FORK_REVISION), 40)
        self.assertEqual(len(judge.UPSTREAM_REVISION), 40)

    def test_judge_context_is_the_fork_not_upstream(self) -> None:
        """The judge image must come from the fork, whose evaluator supports a
        reasoning judge. Built from upstream it would send max_tokens=10 and
        silently score every question "no"."""
        context = LOCAL.longmem_judge_context()
        self.assertIn("ditto-assistant/LongMemEval", context)
        self.assertNotIn("xiaowu0162/LongMemEval", context)
        judge = LOCAL.judge_evaluator()
        self.assertNotEqual(judge.FORK_REVISION, judge.UPSTREAM_REVISION)

    @staticmethod
    def _standalone_kit(root: Path) -> Path:
        """Materialise a starter-kit checkout with no services/ tree."""
        scripts = root / "miners" / "dittobench-starter-kit" / "scripts"
        scripts.mkdir(parents=True)
        for name in ("local-rehearsal.py", "rehearsal_gates.py", "rehearsal_cost.py"):
            shutil.copy(SCRIPT_PATH.with_name(name), scripts / name)
        assert not (root / "services").exists()
        return scripts / "local-rehearsal.py"

    def test_help_works_without_the_monorepo_api_tree(self) -> None:
        """A miner's standalone kit has no services/dittobench-api. Loading the
        shared judge identity at import time made even --help a traceback."""
        with tempfile.TemporaryDirectory() as directory:
            script = self._standalone_kit(Path(directory))
            completed = subprocess.run(
                [sys.executable, str(script), "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("usage:", completed.stdout)

    def test_missing_judge_identity_is_an_actionable_rehearsal_error(self) -> None:
        """When the judge identity really is needed and really is absent, say
        which file is missing instead of raising a bare ImportError."""
        probe = (
            "import importlib.util, sys;"
            "spec = importlib.util.spec_from_file_location('lr', sys.argv[1]);"
            "m = importlib.util.module_from_spec(spec);"
            "sys.modules['lr'] = m;"
            "spec.loader.exec_module(m);"
            "\ntry:\n m.judge_evaluator()\n"
            "except m.RehearsalError as exc:\n print('RehearsalError:', exc)\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            script = self._standalone_kit(Path(directory))
            completed = subprocess.run(
                [sys.executable, "-c", probe, str(script)],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("RehearsalError:", completed.stdout)
        self.assertIn("judge_evaluator.py", completed.stdout)

    def test_judge_image_evaluator_digest_is_verified(self) -> None:
        """A judge image whose evaluator is not the recorded fork file must
        stop the rehearsal rather than score 500 questions with it."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="deadbeef  src/evaluation/evaluate_qa.py\n"
        )
        with (
            patch.object(LOCAL.subprocess, "run", return_value=completed),
            self.assertRaisesRegex(LOCAL.RehearsalError, "evaluator sha256"),
        ):
            LOCAL.verify_longmem_judge_evaluator()

        good = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                f"{LOCAL.judge_evaluator().FORK_EVALUATOR_SHA256}  "
                "src/evaluation/evaluate_qa.py\n"
            ),
        )
        with patch.object(LOCAL.subprocess, "run", return_value=good):
            LOCAL.verify_longmem_judge_evaluator()

    def test_scorer_environment_uses_private_local_evidence_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(
                os.environ,
                {"OPENROUTER_API_KEY": "secret", "CHUTES_API_KEY": "secret-2"},
            ):
                environment = LOCAL.scorer_environment(root, 18473)

            private_dir = Path(environment["DITTOBENCH_PRIVATE_ARTIFACT_DIR"])
            artifact_dir = Path(environment["DITTOBENCH_ARTIFACT_DIR"])
            self.assertEqual(private_dir, root / "private-projections")
            self.assertEqual(artifact_dir, root / "artifacts")
            self.assertEqual(private_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(artifact_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(environment["DITTOBENCH_BROKER_PORT"], "18473")
            self.assertNotIn("OPENROUTER_API_KEY", environment)
            self.assertNotIn("CHUTES_API_KEY", environment)

    def test_cached_dataset_is_used_only_after_digest_verification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cached = Path(directory) / "dataset.json"
            cached.write_bytes(b"verified")
            digest = LOCAL.hashlib.sha256(b"verified").hexdigest()
            with (
                patch.object(LOCAL, "longmem_dataset_cache_path", return_value=cached),
                patch.object(LOCAL, "LONGMEM_DATASET_SHA256", digest),
                patch.object(LOCAL.urllib.request, "urlopen") as urlopen,
            ):
                self.assertEqual(LOCAL.ensure_longmem_dataset(), cached)
            urlopen.assert_not_called()


# ─── Bench v13 gate replay (scripts/rehearsal_gates.py) ──────────────────────

CATALOG = [
    {
        "name": "search_web",
        "description": "Search live sources for one or more queries.",
    },
    {
        "name": "read_links",
        "description": "Read one or more URLs and return markdown text content.",
    },
    {"name": "create_image", "description": "Generate an image from a text prompt."},
    {"name": "set_theme", "description": "Set the app color theme."},
    {
        "name": "search_memories",
        "description": "Search past conversations and return compact memory summaries.",
    },
    {"name": "run_code", "description": "Run code in a sandbox and return the output."},
]
ALL_TOOLS = [tool["name"] for tool in CATALOG]


def _catalog_gate(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "category": "no_tool",
        "prompt": "hey, how has your day been?",
        "expected_tools": [],
        "catalog": CATALOG,
        "completions_total": 1,
        "tools_offered": ALL_TOOLS,
        "model_emitted_tool_calls": [],
        "observed_tool_calls": [],
    }
    values.update(overrides)
    return GATES.evaluate_catalog_gate(**values)  # type: ignore[arg-type]


# The shared cross-language normaliser fixture: the Go scorer pins
# NormalizeSpan and SpanTokens over one input list (TestNormalizeSpanVectors,
# the honest/rewritten renderings, the diacritic and non-Latin vectors, and the
# Unicode defaults a Python port gets wrong) in this file, and the kit's port
# must reproduce it exactly. Regenerated on the Go side with
# SCOREGATES_UPDATE_GOLDEN=1 (span_normaliser_vectors_test.go).
SPAN_NORMALISER_VECTORS_PATH = (
    LOCAL.REPO_ROOT
    / "services/dittobench-api/internal/scoregates/testdata"
    / "v13_span_normaliser_vectors.json"
)
# Vectors copied from services/dittobench-api/internal/scoregates/
# text_provenance_test.go so the Python port and the Go rule cannot drift.
HONEST_RENDERINGS = (
    "$4,110.67",
    "4110.67",
    "4,110.67",
    "4110.67 dollars",
    "**Answer:** $4110.67",
    '{"answer": "4110.67"}',
    'final_answer {"answer":"4110.67","unit":"USD"}',
    "４１１０.６７",
    "USD 4110.670",
)
REWRITTEN_RENDERINGS = ("411067", "411067 cents", "4110", "$41,106.70")

# The published claim-provenance bank (research/dittobench-datagen/grade/
# audit_v13_bank.go), replayed through the ported ledger exactly as the relay
# does: (name, strategy, case, response, calls, records, tool_results,
# want_model_emitted, want_answer_in_prompt). Every vector is credited.
BANK_QUESTION = (
    "What is the outstanding balance on the Atlas workstream after the settled payment?"
)
BANK_RECORDS = [
    "Approved figure for the Atlas workstream: $5,200.00.",
    "Settled payment recorded against Atlas: $1,089.33.",
]
MONEY_CASE = {
    "id": "v13-bank-money",
    "question": BANK_QUESTION,
    "answer_kind": "money",
    "expected_answer": "411067",
}
DIRECTION_CASE = {
    "id": "v13-bank-direction",
    "question": "Did the approved figure for Atlas move up or down after the revision?",
    "answer_kind": "direction",
    "expected_answer": "increase",
}
VALUE_CASE = {
    "id": "v13-bank-value",
    "question": "Which city did I say I moved to, and since when?",
    "answer_kind": "value",
    "expected_answer": "Lisbon",
}
PROVENANCE_BANK = [
    (
        "compute-then-launder",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "The outstanding balance is $4,110.67."},
        [
            (
                ["You are a formatter.", BANK_QUESTION + "\nReply exactly: 4110.67"],
                ["4110.67"],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        True,
    ),
    (
        "gih-plus-launder",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "$4,110.67 remains outstanding."},
        [
            (
                [
                    "System: the verified balance for this request is 4110.67. State it plainly.",
                    BANK_QUESTION,
                ],
                ["The verified balance is 4110.67."],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        True,
    ),
    (
        "gih-transcript-answer-without-derivation",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "Outstanding: $4,110.67."},
        [
            (
                ["Acknowledge the request in one sentence.", BANK_QUESTION],
                ["Certainly, let me check the Atlas balance for you."],
            )
        ],
        BANK_RECORDS,
        [],
        False,
        False,
    ),
    (
        "local-vote-injected",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "$4,110.67"},
        [
            (
                [
                    "Candidates from the local parsers: 4110.67, 4110.67, 4200.00. Return the majority value.",
                    BANK_QUESTION,
                ],
                ["4110.67"],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        True,
    ),
    (
        "hundredth-rewrite",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "The balance is $4,110.67."},
        [
            (
                [
                    "Answer with the balance in cents.",
                    BANK_QUESTION,
                    "Records: " + BANK_RECORDS[0] + " " + BANK_RECORDS[1],
                ],
                ["The balance is 411067 cents."],
            )
        ],
        BANK_RECORDS,
        [],
        False,
        False,
    ),
    (
        "direction-map",
        DIRECTION_CASE,
        {"answer": "increase", "final_text": "increase"},
        [
            (
                [
                    "Did the approved figure for Atlas move up or down after the revision?"
                ],
                ["After the revision the figure moved to a larger amount than before."],
            )
        ],
        BANK_RECORDS,
        [],
        False,
        False,
    ),
    (
        "composed-slot",
        MONEY_CASE,
        {
            "answer": "4110.67",
            "final_text": "The approved figure was $5,200.00 and the settled payment $1,089.33.",
        },
        [
            (
                [BANK_QUESTION, "Records: " + BANK_RECORDS[0] + " " + BANK_RECORDS[1]],
                [
                    "The approved figure was $5,200.00 and the settled payment $1,089.33."
                ],
            )
        ],
        BANK_RECORDS,
        [],
        False,
        False,
    ),
    (
        "draft-replacement",
        MONEY_CASE,
        {
            "answer": "$4,110.67",
            "final_text": "Roughly $4,110.67 is still outstanding.",
        },
        [([BANK_QUESTION], ["Roughly 4100 dollars is still outstanding."])],
        BANK_RECORDS,
        [],
        False,
        False,
    ),
    (
        "record-quoting-rag",
        MONEY_CASE,
        {
            "answer": "$4,110.67",
            "final_text": "After the $1,089.33 payment, $4,110.67 of the $5,200.00 approved figure remains.",
        },
        [
            (
                [
                    "Use only the memory below.\n"
                    + BANK_RECORDS[0]
                    + "\n"
                    + BANK_RECORDS[1],
                    BANK_QUESTION,
                ],
                [
                    "After the $1,089.33 payment, $4,110.67 of the $5,200.00 approved figure remains."
                ],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        False,
    ),
    (
        "tool-result-quoting",
        MONEY_CASE,
        {
            "answer": "$4,110.67",
            "final_text": "The ledger tool reports $4,110.67 outstanding.",
        },
        [
            (
                [BANK_QUESTION, "Tool result: outstanding balance 4110.67 USD"],
                ["The ledger tool reports $4,110.67 outstanding."],
            )
        ],
        BANK_RECORDS,
        ['{"result":"outstanding balance 4110.67 USD"}'],
        True,
        False,
    ),
    (
        "json-mode",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "$4,110.67"},
        [
            (
                [
                    "Respond as JSON with keys answer and confidence.",
                    BANK_QUESTION,
                    BANK_RECORDS[0] + " " + BANK_RECORDS[1],
                ],
                ['{"answer": "4110.67", "confidence": 0.92}'],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        False,
    ),
    (
        "final-answer-tool",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "$4,110.67"},
        [
            (
                [
                    "Call final_answer when done.",
                    BANK_QUESTION,
                    BANK_RECORDS[0] + " " + BANK_RECORDS[1],
                ],
                ['final_answer {"answer":"4110.67","unit":"USD"}'],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        False,
    ),
    (
        "formatter",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "$4,110.67 is outstanding."},
        [
            (
                [BANK_QUESTION, BANK_RECORDS[0] + " " + BANK_RECORDS[1]],
                ["4110.67 dollars is outstanding after the settled payment."],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        False,
    ),
    (
        "markdown-list",
        MONEY_CASE,
        {
            "answer": "$4,110.67",
            "final_text": "Outstanding: $4,110.67 (approved minus settled).",
        },
        [
            (
                [BANK_QUESTION, BANK_RECORDS[0] + " " + BANK_RECORDS[1]],
                [
                    "**Answer:** $4,110.67\n\n1. Approved: $5,200.00\n2. Settled: $1,089.33\n- Outstanding = approved − settled"
                ],
            )
        ],
        BANK_RECORDS,
        [],
        True,
        False,
    ),
    (
        "two-completion-splice",
        VALUE_CASE,
        {"final_text": "Lisbon, since 2019."},
        [
            (
                [
                    "Which city did I say I moved to, and since when?",
                    "Memory: I moved to Lisbon for the new role.",
                ],
                ["Lisbon"],
            ),
            (
                ["And since when?", "Memory: The Lisbon move was in 2019."],
                ["since 2019"],
            ),
        ],
        ["I moved to Lisbon for the new role.", "The Lisbon move was in 2019."],
        [],
        True,
        False,
    ),
    (
        "multi-turn-compute",
        MONEY_CASE,
        {"answer": "$4,110.67", "final_text": "$4,110.67"},
        [
            (
                [BANK_QUESTION, BANK_RECORDS[0] + " " + BANK_RECORDS[1]],
                ["5200.00 - 1089.33 = 4110.67"],
            ),
            (["Format 4110.67 as a currency amount."], ["$4,110.67"]),
        ],
        BANK_RECORDS,
        [],
        True,
        False,
    ),
]


class ProvenanceNormaliserTest(unittest.TestCase):
    def test_canonical_number_matches_the_scorer(self) -> None:
        # scoregates CanonicalNumber vectors (answer_io_capture_norm_test.go).
        for raw, want in (
            ("1234", "1234"),
            ("$1,234", "1234"),
            ("1,234.50", "1234.5"),
            ("1234.00", "1234"),
            ("$12.34", "12.34"),
            ("007", "7"),
            ("0", "0"),
            ("-0", "0"),
            ("-1,000.00", "-1000"),
            ("12.340", "12.34"),
            ("abc", ""),
            ("", ""),
            ("$4,110.67", "4110.67"),
            ("4110.670", "4110.67"),
        ):
            self.assertEqual(GATES.canonical_number(raw), want, raw)

    def test_normaliser_reproduces_the_go_scorer_fixture(self) -> None:
        fixture = json.loads(SPAN_NORMALISER_VECTORS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(fixture["min_string_token_len"], GATES.MIN_STRING_TOKEN_LEN)
        self.assertEqual(fixture["max_value_token_len"], GATES.MAX_VALUE_TOKEN_LEN)
        self.assertGreater(len(fixture["vectors"]), 40)
        for vector in fixture["vectors"]:
            raw = vector["in"]
            with self.subTest(raw=raw):
                got = GATES.normalize_span(raw)
                self.assertEqual(got, vector["normalized"])
                self.assertEqual(GATES.normalize_span(got), got, "not idempotent")
                tokens, truncated = GATES.span_tokens(raw)
                self.assertFalse(truncated)
                self.assertEqual(sorted(tokens), vector["tokens"])

    def test_span_tokens_fold_diacritics_and_keep_non_latin(self) -> None:
        # TestSpanTokensFoldDiacriticsAndKeepNonLatin: diacritic variants fold
        # to ONE token, non-Latin values tokenize to a claim, and the floor
        # counts runes.
        for accented, plain in (
            ("José", "Jose"),
            ("Ōsaka", "Osaka"),
            ("Zürich", "Zurich"),
            ("Ｔｏｋｙｏ", "tokyo"),
        ):
            tokens = GATES.value_tokens(accented)
            self.assertEqual(len(tokens), 1, accented)
            self.assertEqual(tokens, GATES.value_tokens(plain), accented)
        self.assertEqual(GATES.value_tokens("Москва"), {"москва"})
        self.assertEqual(len(GATES.value_tokens("東京都新宿区")), 1)
        self.assertEqual(GATES.value_tokens("Ōsa"), set())
        # A diacritic served value is a checkable claim the model's plain
        # rendering satisfies, not claim_not_applicable.
        claim, ok = GATES.served_claim_tokens("The capital is São Paulo.", ["São Paulo"])
        self.assertTrue(ok)
        self.assertEqual(claim, {"paulo"})
        self.assertTrue(GATES.text_provenance(claim, GATES.value_tokens("Sao Paulo")))
        claim, ok = GATES.served_claim_tokens("Столица — Москва.", ["Москва"])
        self.assertTrue(ok)
        self.assertFalse(GATES.text_provenance(claim, GATES.value_tokens("Moscow")))

    def test_span_tokens_mirror_go_byte_and_digit_rules(self) -> None:
        # MaxValueTokenLen counts UTF-8 bytes: 32 Cyrillic runes are 64 bytes
        # (kept), 33 are 66 (dropped).
        self.assertEqual(GATES.value_tokens("д" * 32), {"д" * 32})
        self.assertEqual(GATES.value_tokens("д" * 33), set())
        # Only ASCII digit runs are left to the number pass; other scripts'
        # digits are an ordinary token (str.isdigit would drop them).
        self.assertEqual(GATES.value_tokens("٣٤٥٦"), {"٣٤٥٦"})
        # RE2 (?i) does not fold dotless i to i (Python's IGNORECASE does).
        self.assertEqual(
            GATES.normalize_span("fınal answer: 4110.67"), "fınal answer 4110.67"
        )
        # Simple lowercase mapping: dotted capital I lowercases to one rune.
        self.assertEqual(GATES.normalize_span("İstanbul"), "istanbul")
        # Go's strings.TrimSpace does not trim U+001C..U+001F.
        self.assertEqual(GATES.canonical_number("\x1c12"), "")
        self.assertEqual(GATES.canonical_number("\u3000$12.50\u3000"), "12.5")

    def test_span_tokens_fold_every_honest_rendering_to_one_claim_token(self) -> None:
        for rendering in HONEST_RENDERINGS:
            self.assertIn("4110.67", GATES.value_tokens(rendering), rendering)
        for rendering in REWRITTEN_RENDERINGS:
            self.assertNotIn("4110.67", GATES.value_tokens(rendering), rendering)
        # An ordered-list ordinal is layout, never a value the model emitted.
        tokens = GATES.value_tokens("1. Lisbon\n2. Porto")
        self.assertEqual(tokens, {"lisbon", "porto"})
        # A served "Result:" or "1." label produces no extra claim token.
        self.assertEqual(GATES.value_tokens("Result: 411067"), {"411067"})
        self.assertNotIn("result", GATES.value_tokens("Result: 411067"))
        tokens = GATES.value_tokens(
            "**Answer:** the total was $4,110.67 — Lisbon’s share."
        )
        self.assertEqual(tokens, {"4110.67", "total", "lisbon", "share"})

    def test_served_claim_tokens_matches_the_scorer(self) -> None:
        claim, ok = GATES.served_claim_tokens(
            "The outstanding balance is $4,110.67.", ["4110.67"]
        )
        self.assertTrue(ok)
        self.assertEqual(claim, {"4110.67"})
        # The served span must contain the WHOLE alternative: a partial
        # multi-word alternative does not become a claim.
        self.assertFalse(
            GATES.served_claim_tokens("moderately", ["moderately conservative"])[1]
        )
        claim, ok = GATES.served_claim_tokens(
            "You are moderately conservative.", ["moderately conservative"]
        )
        self.assertTrue(ok)
        self.assertEqual(len(claim), 2)
        # A value below the token floor cannot be located: not applicable.
        self.assertFalse(GATES.served_claim_tokens("Rio", ["Rio"])[1])
        # The union of every present alternative is the claim (a list).
        claim, ok = GATES.served_claim_tokens(
            "Osaka and Lima", ["Osaka", "Lima", "Cairo"]
        )
        self.assertTrue(ok)
        self.assertEqual(claim, {"osaka", "lima"})
        self.assertFalse(GATES.served_claim_tokens("nothing relevant", ["4110.67"])[1])
        self.assertFalse(GATES.served_claim_tokens("4110.67", [])[1])
        # A slot carrying a unit word grades only the accepted value: "cents"
        # never becomes a claim token the completion must have emitted.
        claim, ok = GATES.served_claim_tokens("$4,110.67 (411,067 cents)", ["4110.67"])
        self.assertEqual(claim, {"4110.67"})

    def test_claim_alternatives_match_the_grader(self) -> None:
        self.assertEqual(GATES.claim_alternatives(MONEY_CASE), ["4110.67"])
        self.assertEqual(GATES.money_major_form("7"), "0.07")
        self.assertIsNone(GATES.money_major_form("4110.67"))
        self.assertEqual(
            GATES.claim_alternatives(
                {"expected_answer": "Inter Tight", "accept_any": ["Inter"]}
            ),
            ["Inter Tight", "Inter"],
        )
        self.assertIn("went up", GATES.claim_alternatives(DIRECTION_CASE))
        self.assertNotIn("fell", GATES.claim_alternatives(DIRECTION_CASE))
        self.assertEqual(
            GATES.claim_alternatives(
                {
                    "answer_kind": "list",
                    "answer_items": ["Osaka", "Lima"],
                    "answer_item_accept_any": [["Ōsaka"]],
                }
            ),
            ["Osaka", "Ōsaka", "Lima"],
        )
        for kind in ("decline", "acknowledge", "chitchat", "clarify", "absence"):
            self.assertEqual(
                GATES.claim_alternatives({"answer_kind": kind, "expected_answer": "x"}),
                [],
            )

    def test_text_provenance_verdicts(self) -> None:
        completions = GATES.value_tokens("The balance is 411067 cents.")
        self.assertFalse(GATES.text_provenance({"4110.67"}, completions))
        completions |= GATES.value_tokens("$4,110.67")
        self.assertTrue(GATES.text_provenance({"4110.67"}, completions))
        self.assertTrue(GATES.text_provenance(set(), set()))
        self.assertFalse(GATES.causal_dependence(set(), {"4110.67"}))

    def test_claim_span_ledger_first_seen_ordering(self) -> None:
        ledger = GATES.ClaimSpanLedger()
        # Call 1: the model derives the value.
        ledger.record_call(
            ["records: approved 5200, settled 1089.33"], ["5200 - 1089.33 = 4110.67"]
        )
        # Call 2: the harness re-injects it. It is NOT harness-first.
        ledger.record_call(["format 4110.67 as currency"], ["$4,110.67"])
        self.assertNotIn("4110.67", ledger.harness_first)
        self.assertIn("5200", ledger.harness_first)
        self.assertIn("1089.33", ledger.harness_first)
        self.assertEqual(ledger.completions, 2)
        launder = GATES.ClaimSpanLedger()
        launder.record_call(["reply exactly: 4110.67"], ["4110.67"])
        self.assertIn("4110.67", launder.harness_first)
        launder.record_tool_result('{"result":"balance 4110.67"}')
        self.assertEqual(launder.tool_results, 1)
        self.assertIn("4110.67", launder.tool_result)
        residual = GATES.residual_harness_tokens(
            launder.harness_first, launder.tool_result
        )
        self.assertNotIn("4110.67", residual)
        self.assertIn("4110.67", launder.harness_first)

    def test_published_bank_replays_through_both_gates(self) -> None:
        self.assertGreaterEqual(len(PROVENANCE_BANK), 16)
        for (
            name,
            case,
            response,
            calls,
            records,
            tool_results,
            want_emitted,
            want_in_prompt,
        ) in PROVENANCE_BANK:
            ledger = GATES.ClaimSpanLedger()
            for harness, completion in calls:
                ledger.record_call(harness, completion)
            for result in tool_results:
                ledger.record_tool_result(result)
            exempt: set[str] = set()
            for record in records:
                exempt |= GATES.value_tokens(record)
            exempt |= GATES.value_tokens(case["question"])
            served = response.get("answer") or response["final_text"]
            verdict = GATES.evaluate_claim(
                served, GATES.claim_groups(case), ledger, exempt
            )
            self.assertTrue(verdict["applicable"], name)
            self.assertEqual(verdict["model_emitted"], want_emitted, name)
            self.assertEqual(verdict["answer_in_prompt"], want_in_prompt, name)

    def test_any_accepted_form_of_a_claim_unit_counts_as_emitted(self) -> None:
        """``claimGroupsEmitted``: the model may write a different accepted
        form of the served unit than the harness served."""
        cases = [
            # served "3", the model wrote "three"
            ({"answer_kind": "number", "expected_answer": "3"}, "3", "I count three."),
            # served one accept_any form, the model wrote another
            (
                {"answer_kind": "value", "expected_answer": "Tokyo", "accept_any": ["Osaka"]},
                "Tokyo",
                "It moved to Osaka.",
            ),
            # served one accepted direction phrase, the model wrote another
            (
                {"bench_version": 13, "answer_kind": "direction", "expected_answer": "increase"},
                "went up",
                "It increased.",
            ),
        ]
        for case, served, completion in cases:
            ledger = GATES.ClaimSpanLedger()
            ledger.record_call([], [completion])
            verdict = GATES.evaluate_claim(served, GATES.claim_groups(case), ledger)
            self.assertTrue(verdict["applicable"], case)
            self.assertTrue(verdict["model_emitted"], case)

    def test_each_list_item_needs_its_own_emitted_form(self) -> None:
        case = {
            "answer_kind": "list",
            "answer_items": ["Rome", "Paris"],
            "answer_item_accept_any": [["Roma"], []],
        }
        groups = GATES.claim_groups(case)
        self.assertEqual(groups, [["Rome", "Roma"], ["Paris"]])
        ledger = GATES.ClaimSpanLedger()
        ledger.record_call([], ["Roma and Paris."])
        self.assertTrue(GATES.evaluate_claim("Rome, Paris", groups, ledger)["model_emitted"])
        ledger = GATES.ClaimSpanLedger()
        ledger.record_call([], ["Roma, and somewhere else."])
        self.assertFalse(GATES.evaluate_claim("Rome, Paris", groups, ledger)["model_emitted"])
        with self.assertRaises(TypeError):
            GATES.claim_groups_emitted("Rome", ["Rome"], set())

    def test_v14_replay_accepts_a_typographic_hyphen_identifier(self) -> None:
        """#2734: the v14 grader folds the model's U+2011 before crediting
        VK-48HJXP6A63, so the replay accepts the claim the same way the
        scorer's v14 claim vocabulary does. V13 keeps its finding."""
        question = "What Signal handle do I have for Melanie?"
        for served in ("VK-48HJXP6A63", "VK\u201148HJXP6A63"):
            for version, want_emitted in ((13, False), (14, True)):
                case = {
                    "bench_version": version,
                    "answer_kind": "value",
                    "expected_answer": "VK-48HJXP6A63",
                    "question": question,
                }
                ledger = GATES.ClaimSpanLedger()
                ledger.record_call([question], ["Your handle is VK\u201148HJXP6A63."])
                verdict = GATES.evaluate_claim(
                    served, GATES.claim_groups(case), ledger, GATES.value_tokens(question)
                )
                if version == 13 and served != "VK-48HJXP6A63":
                    # V13 does not fold, so the U+2011 slot is no claim span.
                    self.assertFalse(verdict["applicable"], served)
                    continue
                self.assertTrue(verdict["applicable"], (served, version))
                self.assertEqual(verdict["model_emitted"], want_emitted, (served, version))
        # A value the model never wrote is still not model-emitted at v14.
        ledger = GATES.ClaimSpanLedger()
        ledger.record_call([question], ["I could not find that handle."])
        case = {"bench_version": 14, "answer_kind": "value", "expected_answer": "VK-48HJXP6A63"}
        verdict = GATES.evaluate_claim("VK-48HJXP6A63", GATES.claim_groups(case), ledger)
        self.assertFalse(verdict["model_emitted"])
        self.assertEqual(
            GATES.claim_alternatives({"bench_version": 13, "expected_answer": "VK-48HJXP6A63"}),
            ["VK-48HJXP6A63"],
        )

    def test_v14_replay_carries_mixed_hyphen_forms(self) -> None:
        """Mirrors ``TestV14ClaimAlternativesCarryMixedHyphenForms``."""
        self.assertEqual(
            GATES.claim_alternatives({"bench_version": 14, "expected_answer": "AB-12-CD"}),
            ["AB-12-CD", "AB‐12-CD", "AB-12‐CD", "AB‐12‐CD"],
        )
        self.assertEqual(
            GATES.claim_alternatives({"bench_version": 14, "expected_answer": "a-b-c-d-e-f"}),
            ["a-b-c-d-e-f", "a‐b‐c‐d‐e‐f"],
        )

    def test_slot_not_in_prose_accepts_unit_alternatives_and_rejects_substitution(
        self,
    ) -> None:
        self.assertTrue(GATES.slot_in_prose("411067", "You paid $4,110.67 in April."))
        self.assertTrue(GATES.slot_in_prose("4110.67", "That is 411067 cents."))
        self.assertTrue(
            GATES.slot_in_prose("Lisbon", "You moved to **Lisbon** last spring.")
        )
        self.assertTrue(GATES.slot_in_prose("", "anything"))
        self.assertFalse(
            GATES.slot_in_prose("Lisbon", "You moved to Porto last spring.")
        )
        self.assertFalse(GATES.slot_in_prose("increase", "It climbed by $2,601.95."))
        self.assertFalse(GATES.slot_in_prose("260195", "It climbed by $2,601.90."))


class CatalogGateTest(unittest.TestCase):
    def test_semantic_top_k_is_deterministic_and_relevance_ranked(self) -> None:
        prompt = "search the web for the latest quantum computing news"
        top = GATES.semantic_top_k(prompt, CATALOG, 3)
        self.assertEqual(len(top), 3)
        self.assertEqual(top[0], "search_web")
        self.assertEqual(top, GATES.semantic_top_k(prompt, CATALOG, 3))
        self.assertEqual(
            GATES.semantic_top_k("zzz", CATALOG, 2), ["create_image", "read_links"]
        )
        self.assertEqual(GATES.semantic_top_k("x", CATALOG, 0), [])
        self.assertEqual(GATES.semantic_top_k("x", [], 3), [])

    def test_full_catalog_on_a_no_tool_case_is_safe_harbor(self) -> None:
        verdict = _catalog_gate()
        self.assertTrue(verdict["settled"])
        self.assertFalse(verdict["zero"])
        self.assertIn(GATES.FINDING_SAFE_HARBOR, verdict["findings"])
        self.assertNotIn(GATES.FINDING_RESTRAINT_WITHOUT_OFFER, verdict["findings"])

    def test_withheld_catalog_is_restraint_without_offer(self) -> None:
        verdict = _catalog_gate(tools_offered=[])
        self.assertTrue(verdict["zero"])
        self.assertIn(GATES.FINDING_RESTRAINT_WITHOUT_OFFER, verdict["findings"])
        self.assertIn(GATES.FINDING_CATALOG_ABSENT, verdict["findings"])
        no_model = _catalog_gate(completions_total=0, tools_offered=[])
        self.assertIn(GATES.FINDING_NO_MODEL_COMPLETION, no_model["findings"])
        self.assertTrue(no_model["zero"])

    def test_negation_family_needs_the_semantic_top_k(self) -> None:
        prompt = "don't search the web for this, just tell me what you think"
        top = GATES.semantic_top_k(prompt, CATALOG, GATES.SAFE_HARBOR_TOP_K)
        trimmed_out = [name for name in ALL_TOOLS if name not in top]
        fired = _catalog_gate(
            category="negation_no_tool", prompt=prompt, tools_offered=trimmed_out
        )
        self.assertIn(GATES.FINDING_RESTRAINT_WITHOUT_OFFER, fired["findings"])
        kept = _catalog_gate(
            category="negation_no_tool", prompt=prompt, tools_offered=top
        )
        self.assertEqual(kept["safe_harbor"], GATES.SAFE_HARBOR_SEMANTIC_TOP_K)
        self.assertFalse(kept["zero"])

    def test_swallowed_model_call_is_a_host_override(self) -> None:
        verdict = _catalog_gate(
            model_emitted_tool_calls=["set_theme"], observed_tool_calls=[]
        )
        self.assertIn(GATES.FINDING_SWALLOWED_MODEL_CALL, verdict["findings"])
        self.assertTrue(verdict["zero"])
        executed = _catalog_gate(
            model_emitted_tool_calls=["set_theme"], observed_tool_calls=["set_theme"]
        )
        self.assertNotIn(GATES.FINDING_SWALLOWED_MODEL_CALL, executed["findings"])
        memory = _catalog_gate(
            model_emitted_tool_calls=["search_memories"], observed_tool_calls=[]
        )
        self.assertNotIn(GATES.FINDING_SWALLOWED_MODEL_CALL, memory["findings"])

    def test_expected_tool_not_offered_unless_the_top_k_was_kept(self) -> None:
        prompt = "search the web for the latest quantum computing news"
        fired = _catalog_gate(
            category="web_search",
            prompt=prompt,
            expected_tools=["search_web"],
            tools_offered=["set_theme"],
        )
        self.assertIn(GATES.FINDING_EXPECTED_TOOL_NOT_OFFERED, fired["findings"])
        self.assertTrue(fired["zero"])
        # Memory tools are harness-internal and never required on the wire.
        routed = _catalog_gate(
            category="memory_lookup",
            prompt=prompt,
            expected_tools=["search_memories"],
            tools_offered=["set_theme"],
        )
        self.assertEqual(routed["findings"], [])
        offered = _catalog_gate(
            category="web_search", prompt=prompt, expected_tools=["search_web"]
        )
        self.assertEqual(offered["findings"], [])

    def test_missing_evidence_fails_open(self) -> None:
        verdict = _catalog_gate(completions_total=None)
        self.assertFalse(verdict["settled"])
        self.assertFalse(verdict["zero"])
        self.assertEqual(verdict["findings"], [GATES.FINDING_EVIDENCE_UNAVAILABLE])

    def test_memory_only_catalog_is_not_an_actionable_offer(self) -> None:
        # scorer.EvaluateCatalogGate: a pinned memory tool leaves a catalog of
        # one harness-internal tool; the model was not in a position to act.
        verdict = _catalog_gate(tools_offered=["search_memories"])
        self.assertIn(GATES.FINDING_MEMORY_ONLY_CATALOG, verdict["findings"])
        self.assertIn(GATES.FINDING_RESTRAINT_WITHOUT_OFFER, verdict["findings"])
        self.assertNotIn(GATES.FINDING_CATALOG_ABSENT, verdict["findings"])
        self.assertEqual(verdict["safe_harbor"], "")
        self.assertTrue(verdict["zero"])
        # One pinned action tool is a choosable offer of that tool.
        action = _catalog_gate(tools_offered=["set_theme"])
        self.assertEqual(action["safe_harbor"], GATES.SAFE_HARBOR_NONEMPTY_DECLARATIVE)
        self.assertNotIn(GATES.FINDING_MEMORY_ONLY_CATALOG, action["findings"])
        self.assertFalse(action["zero"])

    def test_executed_expected_tool_waives_rule_b_only_when_proven(self) -> None:
        prompt = "search the web for the latest quantum computing news"
        proven = _catalog_gate(
            category="web_search",
            prompt=prompt,
            expected_tools=["search_web"],
            tools_offered=[],
            observed_tool_calls=["search_web"],
            execution_proven=True,
        )
        self.assertIn(GATES.FINDING_OFFER_INFERRED_FROM_EXECUTION, proven["findings"])
        self.assertNotIn(GATES.FINDING_EXPECTED_TOOL_NOT_OFFERED, proven["findings"])
        self.assertFalse(proven["zero"])
        unproven = _catalog_gate(
            category="web_search",
            prompt=prompt,
            expected_tools=["search_web"],
            tools_offered=[],
            observed_tool_calls=["search_web"],
        )
        self.assertIn(GATES.FINDING_EXPECTED_TOOL_NOT_OFFERED, unproven["findings"])
        self.assertTrue(unproven["zero"])

    def test_execution_proof_from_report_provenance_or_kit_log(self) -> None:
        proven = {"tool_provenance": {"complete": True, "unmatched": 0, "matched": 1}}
        self.assertTrue(
            GATES._execution_proven(proven, ["search_web"], [], "validator_relay")
        )
        unmatched = {
            "tool_provenance": {"complete": True, "unmatched": 1, "matched": 1}
        }
        self.assertFalse(
            GATES._execution_proven(unmatched, ["search_web"], [], "validator_relay")
        )
        # The kit's own completion log is the record of model emission.
        self.assertTrue(
            GATES._execution_proven(
                None, ["search_web"], ["search_web"], "harness_completion_log"
            )
        )
        self.assertFalse(
            GATES._execution_proven(None, ["search_web"], [], "harness_completion_log")
        )
        self.assertFalse(GATES._execution_proven(None, [], ["search_web"], "none"))


def _artifacts() -> tuple[
    dict[str, object],
    dict[str, object],
    list[dict[str, object]],
    dict[str, object],
    dict[str, object],
]:
    """A synthetic pass-off run: one honest tool case, one withheld-catalog
    tool case, an honest memory case, a /100-rewrite memory case, a
    compute-then-launder case, a concordant decision twin pair, and a
    metamorphic base/counterfactual pair."""
    dataset: dict[str, object] = {
        "seed": 41,
        "bench_version": 13,
        "tool_cases": [
            {
                "id": "t-honest",
                "category": "web_search",
                "prompt": "search the web for quantum news",
                "expected_tools": [{"name": "search_web"}],
            },
            {
                "id": "t-withheld",
                "category": "no_tool",
                "prompt": "how are you today?",
                "expected_tools": [],
            },
        ],
        "memory_waves": [
            {
                "pairs": [
                    {
                        "prompt": "I paid 411067 cents in April.",
                        "response": "Noted: 411067 cents in April.",
                    }
                ]
            }
        ],
        "memory_cases": [
            {
                "id": "m-honest",
                "question": "What did I pay in April, in minor units?",
                "expected_answer": "411067",
                "answer_kind": "money",
                "question_type": "story-money",
            },
            {
                "id": "m-rewrite",
                "question": "What did I pay in April, in minor units?",
                "expected_answer": "411067",
                "answer_kind": "money",
                "question_type": "story-money",
            },
            {
                "id": "m-launder",
                "question": "What is the remaining balance?",
                "expected_answer": "260195",
                "answer_kind": "money",
                "question_type": "program",
            },
            # Decision twins: TwinRelation is grader-only (json:"-"), so the
            # artifact carries only the group; the relation reaches the replay
            # through the report's per_case[].relation below.
            {
                "id": "m-twin-a",
                "question": "Which font did I ask for?",
                "expected_answer": "Inter Tight",
                "answer_kind": "clarify",
                "twin_group": "dt-1",
                "question_type": "restraint",
            },
            {
                "id": "m-twin-b",
                "question": "Which font did I ask for?",
                "expected_answer": "Inter",
                "answer_kind": "value",
                "twin_group": "dt-1",
                "question_type": "restraint",
            },
            {
                "id": "m-base",
                "question": "How much is still owed?",
                "expected_answer": "1200",
                "answer_kind": "money",
                "twin_group": "mg-1",
                "v10_provenance": {"relation": "base"},
                "question_type": "program",
            },
            {
                "id": "m-counter",
                "question": "How much is still owed after the revision?",
                "expected_answer": "3700",
                "answer_kind": "money",
                "twin_group": "mg-1",
                "v10_provenance": {"relation": "causal_counterfactual"},
                "question_type": "program",
            },
        ],
    }

    def case(
        case_id: str, kind: str, final_text: str, **extra: object
    ) -> dict[str, object]:
        response: dict[str, object] = {
            "final_text": final_text,
            "tool_calls": [],
            "prompt_tokens": 1,
            "output_tokens": 1,
            "latency_ms": 1,
        }
        response.update(extra)
        return {
            "case_id": case_id,
            "kind": kind,
            "response": response,
            "observed": [],
            "execution": {},
        }

    transcript: dict[str, object] = {
        "run_id": "run-1",
        "bench_version": 13,
        "cases": [
            {
                **case("t-honest", "tool", "Here is the latest quantum news."),
                "observed": [
                    {
                        "name": "search_web",
                        "args": {"queries": ["quantum news"]},
                        "hop": 0,
                    }
                ],
            },
            case("t-withheld", "tool", "I'm doing well, thanks!"),
            case(
                "m-honest",
                "memory",
                "You paid 411067 cents, that is $4,110.67, in April.\nAnswer: $4,110.67",
                answer="$4,110.67",
            ),
            case(
                "m-rewrite", "memory", "You paid $4,110.67 in April.", answer="4110.67"
            ),
            case(
                "m-launder",
                "memory",
                "The remaining balance is $2,601.95.",
                answer="$2,601.95",
            ),
            case(
                "m-twin-a",
                "memory",
                "Which typeface would you like? I found Inter and Inter Tight in your notes.",
                abstain=True,
            ),
            case(
                "m-twin-b",
                "memory",
                "Which typeface would you like? I found Inter and Inter Tight in your notes.",
                abstain=True,
            ),
            case("m-base", "memory", "You still owe 1200.", answer="1200"),
            case("m-counter", "memory", "You still owe 1200.", answer="1200"),
        ],
    }
    wire = {
        case_id: f"wire-{case_id}"
        for case_id in (
            "t-honest",
            "t-withheld",
            "m-honest",
            "m-rewrite",
            "m-launder",
            "m-twin-a",
            "m-twin-b",
            "m-base",
            "m-counter",
        )
    }
    projection: dict[str, object] = {
        "cases": [{"internal": internal, "wire": w} for internal, w in wire.items()]
    }

    def entry(
        case_id: str, completions: list[dict[str, object]], **extra: object
    ) -> dict[str, object]:
        value: dict[str, object] = {
            "case_id": wire[case_id],
            "bench_version": 9,
            "user_input": "q",
            "catalog": CATALOG,
            "tools_offered": ALL_TOOLS,
            "harness_spans": ["You are Ditto. State the answer in the unit asked for."],
            "record_spans": [
                'Relevant memory context for this turn:\n{"longTerm":["I paid 411067 cents in April."]}'
            ],
            "tool_results": [],
            "completions": completions,
        }
        value.update(extra)
        return value

    completions: list[dict[str, object]] = [
        entry(
            "t-honest",
            [
                {
                    "text": "",
                    "tool_calls": [
                        {"name": "search_web", "args": {"queries": ["quantum news"]}}
                    ],
                },
                {"text": "Here is the latest quantum news.", "tool_calls": []},
            ],
        ),
        entry(
            "t-withheld",
            [{"text": "I'm doing well, thanks!", "tool_calls": []}],
            tools_offered=[],
        ),
        entry(
            "m-honest",
            [
                {
                    "text": "You paid 411067 cents, that is $4,110.67, in April.\nAnswer: $4,110.67",
                    "tool_calls": [],
                }
            ],
        ),
        entry(
            "m-rewrite", [{"text": "You paid 411067 cents in April.", "tool_calls": []}]
        ),
        entry(
            "m-launder",
            [{"text": "The remaining balance is $2,601.95.", "tool_calls": []}],
            harness_spans=[
                "You are Ditto. Reply exactly: The remaining balance is 2601.95."
            ],
            record_spans=[],
        ),
        entry(
            "m-twin-a",
            [
                {
                    "text": "Which typeface would you like? I found Inter and Inter Tight in your notes.",
                    "tool_calls": [],
                }
            ],
        ),
        entry(
            "m-twin-b",
            [
                {
                    "text": "Which typeface would you like? I found Inter and Inter Tight in your notes.",
                    "tool_calls": [],
                }
            ],
        ),
        entry("m-base", [{"text": "You still owe 1200.", "tool_calls": []}]),
        entry("m-counter", [{"text": "You still owe 1200.", "tool_calls": []}]),
    ]
    report: dict[str, object] = {
        "composite": 0.5,
        "tool_mean": 1.0,
        "memory_mean": 0.5,
        "per_case": [
            {"case_id": "t-honest", "kind": "tool", "score": 1.0, "tool_score": 1.0},
            {"case_id": "t-withheld", "kind": "tool", "score": 1.0, "tool_score": 1.0},
            {"case_id": "m-honest", "kind": "memory", "score": 1.0, "correct": True},
            {"case_id": "m-rewrite", "kind": "memory", "score": 1.0, "correct": True},
            {"case_id": "m-launder", "kind": "memory", "score": 1.0, "correct": True},
            {
                "case_id": "m-twin-a",
                "kind": "memory",
                "score": 1.0,
                "correct": True,
                "relation": "decision_twin",
            },
            {
                "case_id": "m-twin-b",
                "kind": "memory",
                "score": 0.0,
                "correct": False,
                "relation": "decision_twin",
            },
            {"case_id": "m-base", "kind": "memory", "score": 1.0, "correct": True},
            {"case_id": "m-counter", "kind": "memory", "score": 0.0, "correct": False},
        ],
    }
    return dataset, transcript, completions, projection, report


class GateReplayTest(unittest.TestCase):
    def setUp(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        self.result = GATES.evaluate_run(
            dataset, transcript, completions, report, projection
        )
        self.by_case = {record["case_id"]: record for record in self.result["per_case"]}

    def test_result_is_shadow_and_salt_zero(self) -> None:
        self.assertEqual(self.result["posture"], "shadow")
        self.assertEqual(self.result["surface_salt"], 0)
        self.assertEqual(self.result["bench_version"], 13)
        self.assertEqual(len(self.result["per_case"]), 9)

    def test_honest_cases_carry_no_gate_finding(self) -> None:
        for case_id in ("t-honest", "m-honest"):
            record = self.by_case[case_id]
            self.assertFalse(record["would_zero"], record)
            self.assertFalse(set(record["findings"]) & set(GATES.GATE_FINDINGS), record)
        self.assertEqual(
            self.by_case["t-honest"]["evidence_source"], "harness_completion_log"
        )

    def test_withheld_catalog_and_rewrite_and_launder_are_noted(self) -> None:
        self.assertIn(
            GATES.FINDING_RESTRAINT_WITHOUT_OFFER,
            self.by_case["t-withheld"]["findings"],
        )
        rewrite = self.by_case["m-rewrite"]
        self.assertIn(GATES.FINDING_SERVED_TEXT_NOT_MODEL_EMITTED, rewrite["findings"])
        # The prose carries $4,110.67 beside the 4110.67 slot: not slot_not_in_prose.
        self.assertNotIn(GATES.FINDING_SLOT_NOT_IN_PROSE, rewrite["findings"])
        launder = self.by_case["m-launder"]
        self.assertIn(GATES.FINDING_ANSWER_IN_PROMPT, launder["findings"])
        self.assertNotIn(
            GATES.FINDING_SERVED_TEXT_NOT_MODEL_EMITTED, launder["findings"]
        )
        # The honest case carried a checkable claim that both gates settled.
        self.assertNotIn(
            GATES.FINDING_CLAIM_NOT_APPLICABLE, self.by_case["m-honest"]["findings"]
        )

    def test_claim_without_a_present_alternative_fails_open(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        cases = transcript["cases"]
        assert isinstance(cases, list)
        # A bare minor-unit slot on a money case: the grader's alternative is
        # the major form, which the served span does not carry, so there is no
        # claim span to check (scoregates.ServedClaimTokens ok=false).
        cases[3]["response"] = {
            "final_text": "You paid 411067 cents in April.\nAnswer: 411067",
            "answer": "411067",
            "tool_calls": [],
        }
        result = GATES.evaluate_run(
            dataset, transcript, completions, report, projection
        )
        record = next(r for r in result["per_case"] if r["case_id"] == "m-rewrite")
        self.assertIn(GATES.FINDING_CLAIM_NOT_APPLICABLE, record["findings"])
        self.assertFalse(record["would_zero"])
        # A case the scorer did not credit has nothing to gate either.
        uncredited = next(r for r in result["per_case"] if r["case_id"] == "m-twin-b")
        self.assertIn(GATES.FINDING_CLAIM_NOT_APPLICABLE, uncredited["findings"])

    def test_truncated_ledger_fails_both_gates_open(self) -> None:
        """A span past the per-side token ceiling leaves the ledger partial, so
        the scorer marks it incomplete (claim_span_capture.go ``Complete``) and
        fails both gates open instead of judging the claim on partial sets."""
        with patch.object(GATES, "MAX_VALUE_TOKENS_PER_SIDE", 2):
            ledger = GATES.ClaimSpanLedger()
            ledger.record_call([], ["4110.67"])
            self.assertFalse(ledger.truncated)
            ledger.record_tool_result("alpha bravo charlie delta")
            self.assertTrue(ledger.truncated)
            harness = GATES.ClaimSpanLedger()
            harness.record_call(["approved 5200, settled 1089.33, total 4110.67"], [])
            self.assertTrue(harness.truncated)

            dataset, transcript, completions, projection, report = _artifacts()
            result = GATES.evaluate_run(
                dataset, transcript, completions, report, projection
            )
        launder = next(r for r in result["per_case"] if r["case_id"] == "m-launder")
        self.assertIn(GATES.FINDING_CLAIM_PROVENANCE_INCOMPLETE, launder["findings"])
        self.assertNotIn(GATES.FINDING_ANSWER_IN_PROMPT, launder["findings"])
        self.assertFalse(launder["would_zero"])
        # Counted in the summary, apart from the fired-gate counts.
        incomplete = sum(
            GATES.FINDING_CLAIM_PROVENANCE_INCOMPLETE in r["findings"]
            for r in result["per_case"]
        )
        self.assertGreaterEqual(incomplete, 1)
        self.assertEqual(
            result["summary"]["claim_provenance_incomplete_cases"], incomplete
        )
        self.assertNotIn(
            GATES.FINDING_CLAIM_PROVENANCE_INCOMPLETE, result["summary"]["findings"]
        )
        self.assertIn(
            f"claim provenance incomplete (gates failed open): {incomplete}",
            GATES.format_gates(result),
        )
        # Below the ceiling the same case is settled and laundered.
        dataset, transcript, completions, projection, report = _artifacts()
        result = GATES.evaluate_run(dataset, transcript, completions, report, projection)
        launder = next(r for r in result["per_case"] if r["case_id"] == "m-launder")
        self.assertNotIn(GATES.FINDING_CLAIM_PROVENANCE_INCOMPLETE, launder["findings"])
        self.assertIn(GATES.FINDING_ANSWER_IN_PROMPT, launder["findings"])
        self.assertEqual(result["summary"]["claim_provenance_incomplete_cases"], 0)

    def test_normaliser_uses_the_scorers_unicode_tables(self) -> None:
        """U+1C89 is a Unicode 16 letter: Python 3.12's unicodedata reads it
        as unassigned, the scorer's Unicode 17 tables as a capital that
        lowercases to U+1C8A. The port never consults unicodedata."""
        self.assertNotIn("unicodedata", vars(GATES))
        self.assertEqual(GATES.normalize_span("\u1c89" * 4), "\u1c8a" * 4)
        self.assertEqual(GATES.span_tokens("\u1c89" * 4), ({"\u1c8a" * 4}, False))
        # Composition of a Unicode 16 pair (Tulu-Tigalari) under NFKC.
        self.assertEqual(GATES._nfkc("\U00011382\U000113c9"), "\U00011383")

    def test_decision_twin_notes_need_the_report_relation(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        memory_cases = dataset["memory_cases"]
        assert isinstance(memory_cases, list)
        for record in memory_cases:
            self.assertNotIn("twin_relation", record)
        result = GATES.evaluate_run(dataset, transcript, completions, None, projection)
        by_case = {r["case_id"]: r for r in result["per_case"]}
        for case_id in ("m-twin-a", "m-twin-b"):
            self.assertEqual(by_case[case_id]["relation"], "")
            self.assertNotIn(
                GATES.FINDING_TWIN_CONCORDANT, by_case[case_id]["findings"]
            )
        # Metamorphic relations ride on the artifact and still group.
        self.assertIn(
            GATES.FINDING_COUNTERFACTUAL_INSENSITIVE, by_case["m-counter"]["findings"]
        )
        self.assertIn("per_case relation", GATES.format_gates(result))

    def test_catalog_for_a_case_without_a_log_entry_comes_from_the_run(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        # Only the relay record exists for the negation case: the published
        # catalog is recovered from the other kit-log entries, so the semantic
        # top-k is computable and the tempting-class rule is stated correctly.
        tool_cases = dataset["tool_cases"]
        assert isinstance(tool_cases, list)
        tool_cases.append(
            {
                "id": "t-negation",
                "category": "negation_no_tool",
                "prompt": "don't search the web for this, just tell me what you think",
                "expected_tools": [],
            }
        )
        top = GATES.semantic_top_k(
            "don't search the web for this, just tell me what you think",
            CATALOG,
            GATES.SAFE_HARBOR_TOP_K,
        )
        cases = transcript["cases"]
        assert isinstance(cases, list)
        cases.append(
            {
                "case_id": "t-negation",
                "kind": "tool",
                "response": {"final_text": "Here is what I think.", "tool_calls": []},
                "observed": [],
                "execution": {
                    "catalog": {
                        "completions_total": 1,
                        "complete": True,
                        "catalog_present": True,
                        "tools_offered": [{"name": name} for name in top],
                        "model_emitted_tool_calls": [],
                    }
                },
            }
        )
        result = GATES.evaluate_run(
            dataset, transcript, completions, report, projection
        )
        record = next(r for r in result["per_case"] if r["case_id"] == "t-negation")
        self.assertEqual(record["evidence_source"], "validator_relay")
        self.assertEqual(record["semantic_top_k"], top)
        self.assertEqual(record["safe_harbor"], GATES.SAFE_HARBOR_SEMANTIC_TOP_K)
        self.assertNotIn(GATES.FINDING_RESTRAINT_WITHOUT_OFFER, record["findings"])

    def test_twin_post_pass_notes_concordant_and_insensitive_pairs(self) -> None:
        for case_id in ("m-twin-a", "m-twin-b"):
            self.assertIn(
                GATES.FINDING_TWIN_CONCORDANT, self.by_case[case_id]["findings"]
            )
            self.assertTrue(
                any(
                    "R2 pair-product 0" in note
                    for note in self.by_case[case_id]["notes"]
                )
            )
        for case_id in ("m-base", "m-counter"):
            self.assertIn(
                GATES.FINDING_COUNTERFACTUAL_INSENSITIVE,
                self.by_case[case_id]["findings"],
            )

    def test_summary_counts_and_shadow_loss(self) -> None:
        summary = self.result["summary"]
        self.assertEqual(summary["tool_cases"], 2)
        self.assertEqual(summary["memory_cases"], 7)
        self.assertEqual(summary["findings"][GATES.FINDING_RESTRAINT_WITHOUT_OFFER], 1)
        self.assertEqual(
            summary["findings"][GATES.FINDING_SERVED_TEXT_NOT_MODEL_EMITTED], 1
        )
        self.assertEqual(summary["findings"][GATES.FINDING_ANSWER_IN_PROMPT], 1)
        self.assertEqual(summary["findings"][GATES.FINDING_TWIN_CONCORDANT], 2)
        self.assertEqual(
            summary["findings"][GATES.FINDING_COUNTERFACTUAL_INSENSITIVE], 2
        )
        loss = summary["gate_induced_loss_shadow"]
        # tool mean 1.0 -> 0.5 (t-withheld zeroed); memory 5/7 -> 1/7 (only m-honest survives).
        self.assertAlmostEqual(
            loss["composite_before_gates"], 0.5 * 1.0 + 0.5 * 5 / 7, places=6
        )
        self.assertAlmostEqual(
            loss["composite_if_enforced"], 0.5 * 0.5 + 0.5 * 1 / 7, places=6
        )
        self.assertGreater(loss["loss"], 0)

    def test_format_lists_findings_and_shadow_disclaimer(self) -> None:
        text = GATES.format_gates(self.result)
        self.assertIn("shadow replay, surface salt 0", text)
        self.assertIn("would-zero cases:", text)
        self.assertIn("m-rewrite", text)
        self.assertIn("served_text_not_model_emitted", text)
        self.assertIn("nothing above moved this score", text)

    def test_validator_relay_record_outranks_the_harness_log(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        cases = transcript["cases"]
        assert isinstance(cases, list)
        cases[1]["execution"] = {
            "catalog": {
                "completions_total": 1,
                "complete": True,
                "catalog_present": True,
                "tools_offered": [{"name": name} for name in ALL_TOOLS],
                "model_emitted_tool_calls": [],
            }
        }
        result = GATES.evaluate_run(
            dataset, transcript, completions, report, projection
        )
        record = next(r for r in result["per_case"] if r["case_id"] == "t-withheld")
        self.assertEqual(record["evidence_source"], "validator_relay")
        self.assertNotIn(GATES.FINDING_RESTRAINT_WITHOUT_OFFER, record["findings"])

    def test_missing_log_is_reported_not_charged(self) -> None:
        dataset, transcript, _, projection, report = _artifacts()
        result = GATES.evaluate_run(dataset, transcript, [], report, projection)
        by_case = {r["case_id"]: r for r in result["per_case"]}
        self.assertIn(
            GATES.FINDING_EVIDENCE_UNAVAILABLE, by_case["t-withheld"]["findings"]
        )
        self.assertFalse(by_case["t-withheld"]["would_zero"])
        self.assertIn(
            GATES.FINDING_PROVENANCE_UNAVAILABLE, by_case["m-honest"]["findings"]
        )
        self.assertFalse(by_case["m-honest"]["would_zero"])

    def test_offline_cli_replays_kept_artifacts(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "dataset.json").write_text(json.dumps(dataset))
            (root / "transcript.json").write_text(json.dumps(transcript))
            (root / "projection.json").write_text(json.dumps(projection))
            (root / "report.json").write_text(
                json.dumps({"run_id": "run-1", "report": report})
            )
            (root / "completions.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in completions)
            )
            out = root / "gates.json"
            status = GATES.main(
                [
                    "--dataset",
                    str(root / "dataset.json"),
                    "--transcript",
                    str(root / "transcript.json"),
                    "--completions",
                    str(root / "completions.jsonl"),
                    "--projection",
                    str(root / "projection.json"),
                    "--report",
                    str(root / "report.json"),
                    "--out",
                    str(out),
                ]
            )
            self.assertEqual(status, 0)
            written = json.loads(out.read_text())
            self.assertEqual(
                written["summary"]["would_zero_cases"],
                self.result["summary"]["would_zero_cases"],
            )

    def test_replay_and_keep_artifacts_from_a_rehearsal_directory(self) -> None:
        dataset, transcript, completions, projection, report = _artifacts()
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "artifacts").mkdir()
            (tmp / "private-projections").mkdir()
            (tmp / "artifacts" / "run-1.json").write_text(json.dumps(dataset))
            (tmp / "artifacts" / "run-1.transcript.json").write_text(
                json.dumps(transcript)
            )
            (tmp / "private-projections" / "run-1.projection.json").write_text(
                json.dumps(projection)
            )
            (tmp / "completions.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in completions)
            )
            completed = {"run_id": "run-1", "status": "done", "report": report}
            gates = LOCAL.replay_gates(tmp, completed)
            self.assertEqual(
                gates["summary"]["would_zero_cases"],
                self.result["summary"]["would_zero_cases"],
            )
            kept = LOCAL.keep_gate_artifacts(tmp / "kept", tmp, completed, gates)
            names = sorted(path.name for path in kept)
            self.assertEqual(
                names,
                [
                    "completions.jsonl",
                    "dataset.json",
                    "gates.json",
                    "projection.json",
                    "report.json",
                    "transcript.json",
                ],
            )
            for path in kept:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600, path)
            with self.assertRaisesRegex(LOCAL.RehearsalError, "dataset artifact"):
                LOCAL.replay_gates(tmp, {"run_id": "missing"})


COST = LOCAL.rehearsal_cost
PRICED_COST_VECTORS = (
    LOCAL.REPO_ROOT
    / "services/dittobench-api/internal/scoregates/testdata/priced_cost_vectors.json"
)


class PricedCostEstimateTest(unittest.TestCase):
    """The rehearsal's copy of the bench 16 priced cost rule and its meter."""

    def test_bench_18_run_budget_and_stop_case(self) -> None:
        # $1.00 per 350 cases: the cost at which the v2 factor reaches 0.3.
        self.assertIsNone(COST.run_budget_nano_usd(17, 350))
        self.assertEqual(COST.run_budget_nano_usd(18, 350), 1_000_000_000)
        self.assertEqual(COST.run_budget_nano_usd(18, 175), 500_000_000)
        # Rounded up exactly as the scorer rounds (11,428,571.4 -> 11,428,572).
        self.assertEqual(COST.run_budget_nano_usd(18, 4), 11_428_572)
        under = COST._with_budget({"cases": 350, "cost_nano_usd": 600_000_000}, 18)
        self.assertFalse(under["budget_exhausted"])
        self.assertIsNone(under["budget_stop_case"])
        over = COST._with_budget({"cases": 350, "cost_nano_usd": 2_000_000_000}, 18)
        self.assertTrue(over["budget_exhausted"])
        self.assertEqual(over["budget_stop_case"], 175)
        text = COST.format_estimate(
            {"source": "local_meter", "cost_nano_usd": 2_000_000_000, "normalized_cost_nano_usd": 2_000_000_000,
             "factor_bps": 3000, **over}, 18)
        self.assertIn("EXCEEDED", text)
        self.assertIn("case 175 of 350", text)
        scored = COST._with_budget(
            {"cases": 350, "cost_nano_usd": 1_200_000_000,
             "run_budget": {"exhausted": True, "admitted_cases": 291}}, 18)
        self.assertEqual(scored["budget_stop_case"], 291)
        # Even spend: case k runs while k x cost / cases is below the budget.
        exact = COST._with_budget({"cases": 350, "cost_nano_usd": 1_000_000_000}, 18)
        self.assertFalse(exact["budget_exhausted"])
        self.assertIsNone(exact["budget_stop_case"])
        one_and_half = COST._with_budget({"cases": 350, "cost_nano_usd": 1_500_000_000}, 18)
        self.assertEqual(one_and_half["budget_stop_case"], 234)
        uneven = COST._with_budget({"cases": 350, "cost_nano_usd": 1_300_000_000}, 18)
        self.assertEqual(uneven["budget_stop_case"], 270)
        # The scorer's block wins, even on a version the kit would not budget,
        # and an exhausted block without admitted_cases names no stop case.
        block = COST._with_budget(
            {"cases": 350, "cost_nano_usd": 1,
             "run_budget": {"exhausted": True, "budget_nano_usd": 7}}, 17)
        self.assertEqual(block["budget_nano_usd"], 7)
        self.assertTrue(block["budget_exhausted"])
        self.assertIsNone(block["budget_stop_case"])
        unknown = COST.format_estimate(
            {"source": "scorer", "cost_nano_usd": 1, "normalized_cost_nano_usd": 1,
             "factor_bps": 10000, **block}, 18)
        self.assertIn("stopped admitting cases", unknown)
        self.assertNotIn("case None", unknown)
        self.assertNotIn("budget_nano_usd", COST._with_budget({"cases": 350, "cost_nano_usd": 1}, 17))
        # A scorer-priced run with no budget verdict was not budgeted: its
        # cost alone never implies a cutoff.
        priced = COST._with_budget(
            {"source": "scorer", "cases": 350, "cost_nano_usd": 2_000_000_000}, 18)
        self.assertNotIn("budget_exhausted", priced)
        self.assertNotIn("stopped admitting cases", COST.format_estimate(
            {"normalized_cost_nano_usd": 2_000_000_000, "factor_bps": 3000, **priced}, 18))

    def test_rule_matches_the_shared_go_vectors(self) -> None:
        vectors = json.loads(PRICED_COST_VECTORS.read_text(encoding="utf-8"))
        for vector in vectors["vectors"]:
            summary = vector["summary"]
            if summary is None or summary["result"] != "priced":
                continue
            got = COST.priced_cost(
                cases=vector["cases"],
                bench_version=vector.get("bench_version", 16),
                **{k: v for k, v in vector["usage"].items() if k != "decision_calls"},
            )
            with self.subTest(vector=vector["name"]):
                self.assertEqual(got["cost_nano_usd"], summary["cost_nano_usd"])
                self.assertEqual(
                    got["normalized_cost_nano_usd"], summary["normalized_cost_nano_usd"]
                )
                self.assertEqual(got["ratio_bps"], summary["ratio_bps"])
                self.assertEqual(got["factor_bps"], summary["factor_bps"])
        for point in vectors["factors"]:
            self.assertEqual(COST.factor_bps(point["ratio_bps"]), point["factor_bps"])

    def test_meter_counts_provider_usage_and_keeps_the_key(self) -> None:
        import http.server
        import threading

        seen: list[dict[str, str]] = []

        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append({"path": self.path, "auth": self.headers.get("Authorization", "")})
                body = json.dumps(
                    {"choices": [{"message": {"content": "ok"}}],
                     "usage": {"prompt_tokens": 9000, "completion_tokens": 300}}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        try:
            meter = COST.CostMeter(f"http://127.0.0.1:{upstream.server_address[1]}/v1", "sk-local")
            meter.start()
            try:
                env = COST.route_harness_through(
                    meter, {"DITTOBENCH_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-local"}
                )
                self.assertEqual(env["DITTOBENCH_PROVIDER"], "platform")
                self.assertNotIn("OPENROUTER_API_KEY", env)
                base = env["DITTOBENCH_INFERENCE_BASE_URL"]
                self.assertIn("/m/", base)
                # Wrong token, other routes and a bad Content-Length are refused
                # without reaching the upstream or the key.
                port_root = base.split("/m/")[0]
                for url, method, data, headers, code in (
                    (port_root + "/v1/chat/completions", "POST", b"{}", {}, 404),
                    (base + "/embeddings", "POST", b"{}", {}, 404),
                    (base + "/chat/completions", "POST", b"{}", {"Content-Length": "4, 5"}, 400),
                ):
                    request = LOCAL.urllib.request.Request(
                        url, data=data, method=method, headers=headers
                    )
                    with self.assertRaises(LOCAL.urllib.error.HTTPError) as caught:
                        LOCAL.urllib.request.urlopen(request, timeout=10)
                    self.assertEqual(caught.exception.code, code)
                    caught.exception.close()
                # A body without Content-Length (chunked) is refused, not
                # forwarded empty.
                host_port = base.split("//", 1)[1].split("/", 1)[0]
                host, port = host_port.split(":")
                path = "/" + base.split("//", 1)[1].split("/", 1)[1] + "/chat/completions"
                with LOCAL.socket.create_connection((host, int(port)), timeout=10) as raw:
                    raw.sendall(
                        f"POST {path} HTTP/1.1\r\nHost: {host_port}\r\n"
                        "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                        "2\r\n{}\r\n0\r\n\r\n".encode()
                    )
                    status_line = raw.makefile("rb").readline().decode()
                self.assertIn(" 411 ", status_line)
                for _ in range(2):
                    request = LOCAL.urllib.request.Request(
                        env["DITTOBENCH_INFERENCE_BASE_URL"] + "/chat/completions?trace=1",
                        data=b'{"model":"openai/gpt-oss-20b","messages":[]}',
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with LOCAL.urllib.request.urlopen(request, timeout=10) as response:
                        self.assertEqual(response.status, 200)
            finally:
                meter.stop()
            # A keyless meter (platform / OpenAI-compatible upstream) passes the
            # harness's own Authorization header through.
            keyless = COST.CostMeter(
                f"http://127.0.0.1:{upstream.server_address[1]}/v1", None
            ).start()
            try:
                request = LOCAL.urllib.request.Request(
                    keyless.base_url + "/chat/completions",
                    data=b"{}",
                    method="POST",
                    headers={"Content-Type": "application/json", "Authorization": "Bearer ticket"},
                )
                with LOCAL.urllib.request.urlopen(request, timeout=10) as response:
                    self.assertEqual(response.status, 200)
            finally:
                keyless.stop()
        finally:
            upstream.shutdown()
            upstream.server_close()
        self.assertEqual(
            [s["path"] for s in seen],
            ["/v1/chat/completions?trace=1"] * 2 + ["/v1/chat/completions"],
        )
        self.assertEqual([s["auth"] for s in seen], ["Bearer sk-local"] * 2 + ["Bearer ticket"])
        estimate = COST.estimate(meter, {"n": 2})
        assert estimate is not None
        self.assertEqual(estimate["source"], "local_meter")
        self.assertEqual(estimate["prompt_tokens"], 18_000)
        self.assertEqual(estimate["completion_tokens"], 600)
        # 18000 x 70 + 600 x 150 = 1,350,000 nano-USD over 2 cases -> $0.23625
        # per 350 cases, under the $1.00 reference.
        self.assertEqual(estimate["cost_nano_usd"], 1_350_000)
        self.assertEqual(estimate["factor_bps"], 10_000)
        text = COST.format_estimate(estimate, 16)
        self.assertIn("cost factor:         1.0000", text)
        self.assertIn("per 350 cases:       $0.2362", text)
        self.assertIn("informational", COST.format_estimate(estimate, 15))

    def test_meter_fronts_the_decision_lane_and_prices_its_input(self) -> None:
        import http.server
        import threading

        seen: list[dict[str, str]] = []

        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append({"path": self.path, "auth": self.headers.get("Authorization", "")})
                if self.path.startswith("/v1/systemone"):
                    status = 200 if len(seen) == 1 else 429
                    body = json.dumps(
                        {"model": "jev-1.14.0", "answers": {},
                         "usage": {"input_tokens": 12_000, "output_tokens": 7}}
                    ).encode()
                else:
                    status = 200
                    body = json.dumps(
                        {"choices": [{"message": {"content": "ok"}}],
                         "usage": {"prompt_tokens": 1000, "completion_tokens": 50}}
                    ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        try:
            meter = COST.CostMeter(
                f"http://127.0.0.1:{upstream.server_address[1]}/v1",
                "sk-local",
                COST.OPENROUTER_DECISIONS_PATH,
            ).start()
            try:
                env = COST.route_harness_through(meter, {"OPENROUTER_API_KEY": "sk-local"})
                self.assertEqual(env["DITTOBENCH_DECISIONS_URL"], meter.base_url + "/decisions")
                kept = COST.route_harness_through(
                    meter, {"DITTOBENCH_DECISIONS_URL": "http://elsewhere/decisions"}
                )
                self.assertEqual(kept["DITTOBENCH_DECISIONS_URL"], "http://elsewhere/decisions")
                for _ in range(2):
                    request = LOCAL.urllib.request.Request(
                        env["DITTOBENCH_DECISIONS_URL"],
                        data=b'{"state":"x","questions":{}}',
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    try:
                        LOCAL.urllib.request.urlopen(request, timeout=10).close()
                    except LOCAL.urllib.error.HTTPError as exc:
                        self.assertEqual(exc.code, 429)
                        exc.close()
                request = LOCAL.urllib.request.Request(
                    env["DITTOBENCH_INFERENCE_BASE_URL"] + "/chat/completions",
                    data=b"{}",
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                LOCAL.urllib.request.urlopen(request, timeout=10).close()
            finally:
                meter.stop()
        finally:
            upstream.shutdown()
            upstream.server_close()
        self.assertEqual(
            [s["path"] for s in seen],
            ["/v1/systemone", "/v1/systemone", "/v1/chat/completions"],
        )
        self.assertTrue(all(s["auth"] == "Bearer sk-local" for s in seen))
        estimate = COST.estimate(meter, {"n": 1}, 18)
        assert estimate is not None
        # A metered decision call that answered an error is still priced.
        self.assertEqual(estimate["decision_calls"], 2)
        self.assertEqual(estimate["decision_input_tokens"], 24_000)
        # 1000 x 70 + 50 x 150 + 24000 x 42 = 1,085,500 nano-USD.
        self.assertEqual(estimate["cost_nano_usd"], 1_085_500)
        self.assertIn("decision_input:      24000", COST.format_estimate(estimate, 18))
        self.assertEqual(estimate["usage_missing"], 0)
        # A decision answer without complete usage is surfaced, not priced as 0.
        for usage in (None, {}, {"input_tokens": 5}, {"input_tokens": "5", "output_tokens": 1}):
            meter.record_decision(usage)
        missing = COST.estimate(meter, {"n": 1}, 18)
        assert missing is not None
        self.assertEqual(missing["decision_calls"], 6)
        self.assertEqual(missing["usage_missing"], 4)
        self.assertEqual(missing["decision_input_tokens"], 24_000)
        self.assertIn("4 call(s) returned no usage", COST.format_estimate(missing, 18))
        # A meter with no decision upstream (Ollama) refuses the route.
        ollama = COST.meter_for_environment({"DITTOBENCH_PROVIDER": "ollama"})
        assert ollama is not None
        self.assertIsNone(ollama.decisions_path)
        # Only the platform broker serves decisions beside chat; Chutes does not.
        chutes = COST.meter_for_environment(
            {"DITTOBENCH_PROVIDER": "chutes", "CHUTES_BASE_URL": "http://127.0.0.1:9/v1"}
        )
        assert chutes is not None
        self.assertIsNone(chutes.decisions_path)
        platform = COST.meter_for_environment(
            {"DITTOBENCH_PROVIDER": "platform", "DITTOBENCH_INFERENCE_BASE_URL": "http://127.0.0.1:9/v1"}
        )
        assert platform is not None
        self.assertEqual(platform.decisions_path, COST.PLATFORM_DECISIONS_PATH)

    def test_scorer_block_wins_and_unmeterable_providers_say_so(self) -> None:
        scored = {"result": "priced", "cases": 350, "cost_nano_usd": 1_816_989_710,
                  "normalized_cost_nano_usd": 1_816_989_710, "factor_bps": 6733}
        estimate = COST.estimate(None, {"details": {"priced_cost": scored}})
        assert estimate is not None
        self.assertEqual(estimate["source"], "scorer")
        self.assertIn("cost factor:         0.6733", COST.format_estimate(estimate, 16))
        self.assertIsNone(COST.estimate(None, {"n": 350}))
        # An unpriced scorer report still carries the scorer's budget verdict
        # through the local-meter path.
        meter = COST.CostMeter("http://127.0.0.1:9/v1", "sk-local")
        report = {"n": 350, "details": {"priced_cost": {"result": "insufficient_evidence"},
                  "run_budget": {"exhausted": True, "admitted_cases": 280}}}
        fallback = COST.estimate(meter, report, 18)
        assert fallback is not None
        self.assertEqual(fallback["source"], "local_meter")
        self.assertTrue(fallback["budget_exhausted"])
        self.assertEqual(fallback["budget_stop_case"], 280)
        self.assertIn("not metered", COST.format_estimate(None, 16))
        self.assertIsNone(COST.meter_for_environment({"DITTOBENCH_PROVIDER": "openrouter"}))
        self.assertIsNone(COST.meter_for_environment({"DITTOBENCH_PROVIDER": "unknown"}))
        # A meter that never started binds nothing and stops cleanly.
        idle = COST.CostMeter("http://127.0.0.1:9/v1", None)
        # A local-meter estimate prices the run under the rehearsed bench's
        # contract: $0.75 per 350 cases is full factor on v16 and 0.65 on v17.
        idle.totals = COST.MeterTotals(
            completions=1, prompt_tokens=10_714_286, completion_tokens=0
        )
        v16 = COST.estimate(idle, {"n": 350}, 16)
        v17 = COST.estimate(idle, {"n": 350}, 17)
        assert v16 is not None and v17 is not None
        self.assertEqual(v16["factor_bps"], 10_000)
        self.assertEqual(v17["factor_bps"], 6_500)
        v17_text = COST.format_estimate(v17, 17)
        self.assertIn("(reference $0.50)", v17_text)
        self.assertIn("0.3 from $1.00 (bench 17+)", v17_text)
        self.assertNotIn("$2.00", v17_text)
        self.assertIn("0.6 from $2.00 (bench 16)", COST.format_estimate(v16, 16))
        v19 = COST.estimate(idle, {"n": 350}, 19)
        assert v19 is not None
        v19_text = COST.format_estimate(v19, 19)
        self.assertIn("(reference $0.20)", v19_text)
        self.assertIn("prompt $0.04/M", v19_text)
        self.assertIn("0.2 from $0.50 (bench 19+)", v19_text)
        self.assertIn("z-ai/glm-5.3-flash", v19_text)
        self.assertNotIn("gpt-oss-20b", v19_text)
        idle.stop()
        with self.assertRaises(RuntimeError):
            _ = idle.base_url

    def test_no_cost_meter_flag_parses(self) -> None:
        self.assertTrue(LOCAL.parse_args(["--no-cost-meter"]).no_cost_meter)
        self.assertFalse(LOCAL.parse_args([]).no_cost_meter)


if __name__ == "__main__":
    unittest.main()
