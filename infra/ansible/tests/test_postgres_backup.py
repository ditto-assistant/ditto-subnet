#!/usr/bin/env python3
"""Exercise low-space refusal, encryption failure, and exact retention scopes."""

import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "backup", ROOT / "ansible/roles/postgres_backup/files/backup.py"
)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)
spec = importlib.util.spec_from_file_location(
    "drill", ROOT / "scripts/platform-pg-restore-drill.py"
)
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)


def keys(prefix, instant):
    base = prefix + "/" + instant.strftime("%Y/%m/%d/")
    stamp = instant.strftime("%Y%m%dT%H%M%SZ")
    return [
        base + f"ditto_platform_prod-{stamp}.dump.age",
        base + f"globals-{stamp}.sql.age",
        base + f"manifest-{stamp}.json",
    ]


class BackupTest(unittest.TestCase):
    def test_listing_decodes_url_keys_once_and_preserves_opaque_cursor(self):
        for encoding, encoded, expected in (
            (
                "url",
                "daily%2F2026%2F10%2F09%2Fmanifest.json",
                "daily/2026/10/09/manifest.json",
            ),
            ("url", "literal%252Fplus%2Bname", "literal%2Fplus+name"),
            ("", "literal%2Fplus+name", "literal%2Fplus+name"),
        ):
            with self.subTest(encoding=encoding, encoded=encoded):
                body = (
                    '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                    f"<Contents><Key>{encoded}</Key><Size>248</Size>"
                    "<LastModified>2026-10-09T01:26:50Z</LastModified></Contents>"
                    f"<EncodingType>{encoding}</EncodingType>"
                    "<IsTruncated>true</IsTruncated>"
                    "<NextContinuationToken>opaque%2Fcursor+value</NextContinuationToken>"
                    "</ListBucketResult>"
                ).encode()
                final = (
                    b"<ListBucketResult><IsTruncated>false</IsTruncated>"
                    b"</ListBucketResult>"
                )
                client = object.__new__(backup.S3)
                client.request = unittest.mock.Mock(
                    side_effect=[
                        nullcontext(SimpleNamespace(content=body)),
                        nullcontext(SimpleNamespace(content=final)),
                    ]
                )
                self.assertEqual(client.list("daily/")[0]["key"], expected)
                self.assertEqual(
                    client.request.call_args_list[1].args[2]["ContinuationToken"],
                    "opaque%2Fcursor+value",
                )

    def test_real_df_stub_refuses_before_any_export(self):
        with tempfile.TemporaryDirectory() as directory:
            staging = Path(directory)
            stub = staging / "df"
            stub.write_text(
                "#!/bin/sh\n"
                "echo 'Filesystem 1024-blocks Used Available Capacity Mounted'\n"
                "echo 'disk 104857600 94371840 10485760 90% /var/tmp'\n"
            )
            stub.chmod(0o755)
            with (
                patch.dict(
                    os.environ, {"PATH": str(staging) + ":" + os.environ["PATH"]}
                ),
                self.assertRaisesRegex(RuntimeError, "insufficient"),
            ):
                backup.guard_space(1024**3, staging)

    def test_space_guard_accepts_boundary_and_rejects_one_byte_under(self):
        with patch.object(
            subprocess,
            "check_output",
            return_value="header\ndisk 104857600 0 22020096 0% disk\n",
        ):
            backup.guard_space(1024**3, Path("/var/tmp"))
            with self.assertRaises(RuntimeError):
                backup.guard_space(1024**3 + 1, Path("/var/tmp"))

    def test_retention_never_deletes_other_keys_or_incomplete_groups(self):
        now = datetime(2026, 10, 4, tzinfo=UTC)
        runs = [keys("daily", now - timedelta(days=i)) for i in range(32)]
        unexpected = [
            "daily/old.dump",
            "daily/2026/09/03/globals-20260903T000000Z.dump.age",
            "monthly/2026/09/02/manifest-20260902T000000Z.json",
            "daily/2026/09/04/manifest-20260903T000000Z.json",
        ]
        incomplete = keys("daily", now - timedelta(days=100))[:1]
        victims = backup.retention_keys(sum(runs, []) + unexpected + incomplete)
        self.assertEqual(set(victims), set(runs[30] + runs[31]))
        self.assertEqual(len(victims), 6)
        self.assertTrue(all("/manifest-" in victims[index] for index in (0, 3)))

    def test_monthly_retention_keeps_twelve_distinct_months(self):
        months = [
            datetime(2025 + (i // 12), 1 + i % 12, 1, tzinfo=UTC) for i in range(14)
        ]
        duplicate = months[-1] + timedelta(hours=1)
        all_keys = sum(
            [keys("monthly", instant) for instant in months + [duplicate]], []
        )
        victims = backup.retention_keys(all_keys)
        self.assertEqual(
            set(victims),
            set(
                keys("monthly", months[0])
                + keys("monthly", months[1])
                + keys("monthly", months[-1])
            ),
        )

    def test_pg_dump_failure_is_not_hidden_by_a_successful_encryptor(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "encrypted.age"
            age = Path(directory) / "age"
            age.write_text(
                "#!/bin/sh\ncat >/dev/null\nprintf 'age-encryption.org/v1\\nfixture'\n"
            )
            age.chmod(0o755)
            with (
                patch.dict(os.environ, {"PATH": directory + ":" + os.environ["PATH"]}),
                self.assertRaisesRegex(RuntimeError, "export failed"),
            ):
                backup.encrypted_dump(
                    ["sh", "-c", "printf PGDMP; exit 9"],
                    Path("recipient"),
                    destination,
                )

    def test_secret_file_mode_and_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            target = base / "credential"
            target.write_text("synthetic-only")
            target.chmod(0o644)
            with self.assertRaises(RuntimeError):
                backup.protected_file(base, target.name)
            target.chmod(0o600)
            self.assertEqual(backup.protected_file(base, target.name), target)
            (base / "link").symlink_to(target)
            with self.assertRaises(RuntimeError):
                backup.protected_file(base, "link")

    def test_upload_refuses_plaintext_before_creating_any_remote_object(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "archive.dump.age"
            file.write_bytes(b"PGDMP" + b"unencrypted database" * 5)
            client = object.__new__(backup.S3)
            with self.assertRaisesRegex(RuntimeError, "non-age"):
                client.upload("daily/archive.dump.age", file)

    def test_multipart_accepts_exact_limit_but_aborts_one_more_part(self):
        for count in (10000, 10001):
            remaining = count
            operations = []

            def read(_size):
                nonlocal remaining
                if remaining:
                    remaining -= 1
                    return b"x"
                return b""

            file = SimpleNamespace(
                stat=lambda count=count: SimpleNamespace(st_size=count),
                open=lambda _mode: nullcontext(SimpleNamespace(read=read)),
            )

            def request(
                operation, *_args, _operations=operations, _size=count, **_kwargs
            ):
                _operations.append(operation)
                content = (
                    b"<Created><UploadId>synthetic</UploadId></Created>"
                    if operation == "create_multipart_upload"
                    else b"<Completed/>"
                )
                return nullcontext(
                    SimpleNamespace(
                        content=content,
                        headers={"ETag": "synthetic", "Content-Length": str(_size)},
                    )
                )

            client = object.__new__(backup.S3)
            with patch.object(client, "request", side_effect=request):
                if count == 10000:
                    client.upload("manifest.json", file)
                    self.assertIn("complete_multipart_upload", operations)
                    self.assertNotIn("abort_multipart_upload", operations)
                else:
                    with self.assertRaisesRegex(RuntimeError, "multipart limit"):
                        client.upload("manifest.json", file)
                    self.assertIn("abort_multipart_upload", operations)
                    self.assertNotIn("complete_multipart_upload", operations)
                self.assertEqual(operations.count("upload_part"), 10000)

    def test_restore_errors_expose_only_fixed_categories(self):
        # Sensitive SQL split across reads must not enter the public result.
        sensitive = b"ALTER ROLE private PASSWORD 'secret-hash'; signed-url-token "
        result = set()
        drill.classify_restore_errors(
            io.BytesIO(sensitive + b"No space left on device"), result
        )
        self.assertEqual(result, {"disk-full"})
        result = set()
        drill.classify_restore_errors(io.BytesIO(sensitive), result)
        self.assertEqual(result, set())

    def test_sqlstate_diagnostics_ignore_error_text_and_split_prefixes(self):
        # Force a SQLSTATE prefix across the 4096-byte stream boundary.
        private = b"private-row-value PASSWORD 'secret-hash' signed-url-token"
        log = b"x" * 4085 + b"restore-sqlstate:23505 " + private
        log += b"\nrestore-sqlstate:00000 startup\nrestore-sqlstate:58P01 " + private
        self.assertEqual(drill.sqlstates_from_log(io.BytesIO(log)), ["23505", "58P01"])

    def test_check_failure_extracts_identifiers_without_row_values(self):
        errors = (
            b'new row for relation "scores" violates check constraint '
            b'"scores_bench_version_floor"\nDETAIL: secret-row-value signed-url-token\n'
            b'check constraint "other_check" of relation "other_table" '
            b"is violated by some row"
        )
        categories, checks = set(), set()
        drill.classify_restore_errors(io.BytesIO(errors), categories, checks)
        self.assertEqual(
            checks,
            {("scores", "scores_bench_version_floor"), ("other_table", "other_check")},
        )
        self.assertEqual(categories, {"check-violation"})

    def test_check_report_rejects_identifiers_fabricated_by_row_content(self):
        output = io.StringIO()
        with (
            patch.object(
                drill.subprocess,
                "check_output",
                return_value='[["scores","known_check"]]',
            ),
            redirect_stdout(output),
        ):
            drill.report_check_names(
                "container",
                "role",
                {("scores", "known_check"), ("private_row_token", "secret_value")},
            )
        self.assertEqual(
            output.getvalue(),
            'Restore CHECK identifiers: [["scores", "known_check"]]\n',
        )

    def manifest(self):
        return {
            "format_version": 1,
            "database": "ditto_platform_prod",
            "started_at": "2026-10-04T06:30:00+00:00",
            "completed_at": "2026-10-04T06:40:00+00:00",
            "server_version_num": 170004,
            "database_locale": dict(drill.DATABASE_LOCALE),
            "alembic_version": "abcdef",
            "row_counts": dict.fromkeys(backup.TABLES, 100),
            "objects": [
                {
                    "name": "ditto_platform_prod-20261004T063000Z.dump.age",
                    "sha256": "a" * 64,
                    "size": 100,
                },
                {
                    "name": "globals-20261004T063000Z.sql.age",
                    "sha256": "b" * 64,
                    "size": 100,
                },
            ],
        }

    def test_drill_rejects_stale_future_and_substituted_manifests(self):
        manifest = self.manifest()
        now = datetime(2026, 10, 4, 9, tzinfo=UTC)
        self.assertEqual(drill.validate_manifest(manifest, "20261004T063000Z", now), 17)
        for wrong_now in (now + timedelta(days=2), now - timedelta(days=1)):
            with self.assertRaises(ValueError):
                drill.validate_manifest(manifest, "20261004T063000Z", wrong_now)
        manifest["objects"][0]["name"] = "../source.dump"
        with self.assertRaises(ValueError):
            drill.validate_manifest(manifest, "20261004T063000Z", now)

    def test_drill_count_tolerance_and_empty_restore(self):
        drill.compare_counts({"agents": 100}, {"agents": 105})
        for actual in ({"agents": 106}, {"agents": 0}, {"unknown": 100}):
            with self.assertRaises(ValueError):
                drill.compare_counts({"agents": 100}, actual)

    def test_drill_requires_exact_source_locale(self):
        for key, value in (
            ("encoding", "LATIN1"),
            ("collate", "en_US.utf8"),
            ("ctype", "en_US.utf8"),
            ("locale_provider", "i"),
        ):
            manifest = self.manifest()
            manifest["database_locale"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                drill.validate_database_locale(manifest, "20261004T063000Z")
        for value in (None, {}, "C.UTF-8"):
            manifest = self.manifest()
            manifest["database_locale"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                drill.validate_database_locale(manifest, "20261004T063000Z")

    def test_only_exact_first_backup_can_omit_locale(self):
        manifest = self.manifest()
        del manifest["database_locale"]
        manifest["objects"] = [
            {"name": name, "sha256": digest}
            for name, digest in drill.LEGACY_DIGESTS.items()
        ]
        drill.validate_database_locale(manifest, drill.LEGACY_STAMP)
        with self.assertRaises(ValueError):
            drill.validate_database_locale(manifest, "20261004T063000Z")
        manifest["objects"][0]["sha256"] = "a" * 64
        with self.assertRaises(ValueError):
            drill.validate_database_locale(manifest, drill.LEGACY_STAMP)

    def test_drill_allows_five_minutes_of_clock_skew_but_no_more(self):
        data = self.manifest()
        data["completed_at"] = "2026-10-04T06:31:00+00:00"
        now = datetime(2026, 10, 4, 6, 26, tzinfo=UTC)
        self.assertEqual(drill.validate_manifest(data, "20261004T063000Z", now), 17)
        with self.assertRaises(ValueError):
            drill.validate_manifest(
                data, "20261004T063000Z", now - timedelta(seconds=1)
            )

    def test_mirror_config_rejects_hippius_plain_http_and_embedded_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            self.assertIsNone(backup.load_mirror_config(base))
            cfg = base / "mirror.json"
            bad_payloads = (
                {"endpoint": "https://s3.hippius.com", "bucket": "dr"},
                {"endpoint": "http://s3.us-west-004.backblazeb2.com", "bucket": "dr"},
                {
                    "endpoint": "https://s3.us-west-004.backblazeb2.com",
                    "bucket": "bad/bucket",
                },
                {
                    "endpoint": "https://s3.us-west-004.backblazeb2.com",
                    "bucket": "dr",
                    "secret_key": "never-store-here",
                },
            )
            for payload in bad_payloads:
                cfg.write_text(backup.json.dumps(payload))
                cfg.chmod(0o600)
                with self.assertRaises(RuntimeError):
                    backup.load_mirror_config(base)
            cfg.write_text(
                backup.json.dumps(
                    {
                        "endpoint": "https://s3.us-west-004.backblazeb2.com/",
                        "bucket": "ditto-pg-dr",
                        "region": "us-west-004",
                        "label": "b2-dr",
                        "required": True,
                    }
                )
            )
            cfg.chmod(0o600)
            loaded = backup.load_mirror_config(base)
            self.assertEqual(
                loaded["endpoint"], "https://s3.us-west-004.backblazeb2.com"
            )
            self.assertEqual(loaded["bucket"], "ditto-pg-dr")
            self.assertEqual(loaded["label"], "b2-dr")
            self.assertTrue(loaded["required"])

    def test_load_mirror_config_rejects_aws_credentials_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = base / "mirror.json"
            for bad in (
                {
                    "endpoint": "https://s3.us-west-004.backblazeb2.com",
                    "bucket": "ditto-pg-dr",
                    "aws_access_key_id": "AKIA...",
                },
                {
                    "endpoint": "https://s3.us-west-004.backblazeb2.com",
                    "bucket": "ditto-pg-dr",
                    "secret_access_key": "nope",
                },
                {
                    "endpoint": "https://s3.us-west-004.backblazeb2.com",
                    "bucket": "ditto-pg-dr",
                    "unexpected_field": 123,
                },
                {
                    "endpoint": "https://s3.us-west-004.backblazeb2.com",
                    "bucket": "ditto-pg-dr",
                    "required": "false",
                },
            ):
                cfg.write_text(backup.json.dumps(bad))
                cfg.chmod(0o600)
                with self.assertRaises(RuntimeError):
                    backup.load_mirror_config(base)

    def run_backup(self, mirror=None, fail=()):
        """Run backup() with a fake database and two fake object stores."""
        stores = {"Hippius": {}, "dr": {}}
        test = self

        class FakeS3:
            def __init__(self, _directory, **target):
                self.name = target.get("label", "Hippius")
                if self.name == "dr":
                    test.assertEqual(target["access_key_file"], "mirror-access-key-id")
                    test.assertEqual(
                        target["secret_key_file"], "mirror-secret-access-key"
                    )

            def upload(self, key, file):
                if self.name in fail:
                    raise backup.S3OperationError(self.name, "upload_part", 403)
                stores[self.name][key] = file.read_bytes()

            def list(self, prefix):
                test.assertEqual(self.name, "Hippius", "the mirror is never listed")
                old = datetime(2025, 1, 1, tzinfo=UTC)
                runs = [keys("daily", old + timedelta(days=i)) for i in range(31)]
                return [{"key": k} for k in sum(runs, [])] if "daily" in prefix else []

            def delete(self, key):
                test.assertEqual(self.name, "Hippius", "the mirror is never pruned")
                deleted.append(key)

        deleted = []
        metadata = {"snapshot": "s", "database_bytes": 1, "alembic_version": "a"}
        transaction = unittest.mock.Mock()
        transaction.stdout.readline.return_value = backup.json.dumps(metadata)
        transaction.wait.return_value = 0
        transaction.poll.return_value = 0
        error = None
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "state").mkdir()
            (base / "age-recipient").write_text("age1synthetic")
            (base / "age-recipient").chmod(0o600)
            if mirror is not None:
                (base / "mirror.json").write_text(mirror)
                (base / "mirror.json").chmod(0o600)
            log = io.StringIO()
            previous = os.umask(0o077)
            try:
                with (
                    patch.object(backup, "S3", FakeS3),
                    patch.object(backup, "guard_space"),
                    patch.object(
                        backup,
                        "encrypted_dump",
                        side_effect=lambda _c, _r, out: out.write_bytes(b"x" * 32),
                    ),
                    patch.object(subprocess, "Popen", return_value=transaction),
                    patch.object(subprocess, "check_output", return_value="pg_dump 17"),
                    redirect_stderr(log),
                ):
                    backup.backup(base, base, base / "state")
            except RuntimeError as caught:
                error = str(caught)
            finally:
                os.umask(previous)
            markers = {file.name for file in (base / "state").iterdir()}
        return SimpleNamespace(
            primary=stores["Hippius"],
            mirror=stores["dr"],
            deleted=deleted,
            markers=markers,
            error=error,
            log=log.getvalue(),
        )

    def mirror_json(self, **changes):
        return backup.json.dumps(
            {"endpoint": "https://s3.example.com", "bucket": "b", "label": "dr"}
            | changes
        )

    def test_backup_without_a_mirror_is_unchanged(self):
        run = self.run_backup()
        self.assertIsNone(run.error)
        self.assertIn("/manifest-", list(run.primary)[2])
        self.assertEqual(len(run.deleted), 3)
        self.assertEqual(run.markers, {"last_success"})

    def test_mirror_gets_identical_objects_and_is_never_listed_or_pruned(self):
        run = self.run_backup(self.mirror_json())
        self.assertIsNone(run.error)
        self.assertEqual(run.mirror, run.primary)
        self.assertEqual(list(run.mirror), list(run.primary))
        self.assertEqual(run.markers, {"last_success", "last_mirror_success"})

    def test_unusable_mirror_settings_never_stop_the_primary(self):
        for broken in ("{not json", "[]", self.mirror_json(endpoint="http://x")):
            with self.subTest(broken=broken):
                run = self.run_backup(broken)
                self.assertGreaterEqual(len(run.primary), 3)
                self.assertEqual(run.markers, {"last_success"})
                self.assertRegex(run.error, r"^primary=ok mirror=\w+$")

    def test_mirror_is_attempted_when_the_primary_key_is_dead(self):
        run = self.run_backup(self.mirror_json(), fail=("Hippius",))
        self.assertGreaterEqual(len(run.mirror), 3)
        self.assertEqual(run.markers, {"last_mirror_success"})
        self.assertEqual(run.error, "primary=http-403 mirror=ok")

    def test_required_decides_whether_a_failed_mirror_fails_the_run(self):
        run = self.run_backup(self.mirror_json(), fail=("dr",))
        self.assertEqual(run.error, "primary=ok mirror=http-403")
        self.assertEqual(run.markers, {"last_success"})
        run = self.run_backup(self.mirror_json(required=False), fail=("dr",))
        self.assertIsNone(run.error)
        self.assertIn("mirror skipped (http-403)", run.log)

    def test_sigterm_is_not_swallowed_as_a_failed_copy(self):
        with (
            patch.object(
                backup, "load_mirror_config", side_effect=backup.BackupInterrupted
            ),
            self.assertRaises(backup.BackupInterrupted),
        ):
            backup.ship_to_mirror(Path("/nonexistent"), [], None, [])

    def test_drill_opens_only_the_requested_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(drill.backup, "S3") as client:
                drill.connect(base, "primary")
                client.assert_called_once_with(base)
                client.reset_mock()
                with self.assertRaisesRegex(RuntimeError, "not configured"):
                    drill.connect(base, "mirror")
                (base / "mirror.json").write_text(self.mirror_json())
                (base / "mirror.json").chmod(0o600)
                drill.connect(base, "mirror")
                target = client.call_args.kwargs
                self.assertEqual(target["endpoint"], "https://s3.example.com")
                self.assertEqual(target["access_key_file"], "mirror-access-key-id")
                client.reset_mock()
                with self.assertRaises(ValueError):
                    drill.connect(base, "other")
                client.assert_not_called()

    def test_storage_error_carries_no_url(self):
        client = object.__new__(backup.S3)
        client.client = SimpleNamespace(
            generate_presigned_url=lambda *_a, **_k: "https://signed.example/?sig=x"
        )
        client.http = SimpleNamespace(
            request=lambda *_a, **_k: SimpleNamespace(
                status_code=403, close=lambda: None
            )
        )
        with self.assertRaises(backup.S3OperationError) as caught:
            client.request("list_objects_v2", "GET", {})
        self.assertNotIn("https://", str(caught.exception))
        self.assertEqual(backup.error_tag(caught.exception), "http-403")


if __name__ == "__main__":
    unittest.main()
