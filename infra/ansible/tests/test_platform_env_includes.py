"""The included GitHub settings must remain shell-sourceable in the full env."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from ansible.plugins.filter.core import FilterModule
from jinja2 import Environment, FileSystemLoader, StrictUndefined

TEMPLATES = Path(__file__).resolve().parents[1] / "roles/platform_app/templates"
BEGIN = "# BEGIN ANSIBLE MANAGED GITHUB LINK"
END = "# END ANSIBLE MANAGED GITHUB LINK"
DITTO_BEGIN = "# BEGIN ANSIBLE MANAGED DITTO LINK"
DITTO_END = "# END ANSIBLE MANAGED DITTO LINK"


class PlatformEnvironmentIncludesTest(unittest.TestCase):
    def test_github_block_preserves_shell_assignment_boundaries(self):
        parent = (TEMPLATES / "platform.env.j2").read_text()
        block = parent[parent.index(BEGIN) : parent.index(END) + len(END)]
        for keep_newline in (False, True):
            for enabled in (False, True):
                with self.subTest(keep_newline=keep_newline, enabled=enabled):
                    env = Environment(
                        loader=FileSystemLoader(TEMPLATES),
                        trim_blocks=True,
                        keep_trailing_newline=keep_newline,
                        undefined=StrictUndefined,
                    )
                    env.filters.update(FilterModule().filters())
                    rendered = env.from_string(block).render(
                        platform_github_link_enabled=enabled,
                        platform_github_link_client_id="synthetic-client",
                        platform_secrets={
                            "github_link_client_secret": "synthetic-secret"
                        },
                        platform_github_link_redirect_url="https://example.com/callback",
                        platform_github_link_timeout_seconds=10,
                    )
                    with tempfile.TemporaryDirectory() as directory:
                        fixture = Path(directory) / "platform.env"
                        fixture.write_text(rendered)
                        result = subprocess.run(
                            [
                                "bash",
                                "--noprofile",
                                "--norc",
                                "-euc",
                                '. "$1"; test "$GITHUB_LINK_TIMEOUT_SECONDS" = 10; '
                                'test "$GITHUB_LINK_ENABLED" = "$2"; '
                                'test "$GITHUB_LINK_CLIENT_ID" = synthetic-client; '
                                'test "$GITHUB_LINK_CLIENT_SECRET" = synthetic-secret; '
                                'test "$GITHUB_LINK_REDIRECT_URL" = https://example.com/callback',
                                "platform-env-test",
                                str(fixture),
                                str(enabled).lower(),
                            ],
                            capture_output=True,
                            text=True,
                            timeout=5,
                        )
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_ditto_block_preserves_shell_assignment_boundaries(self):
        parent = (TEMPLATES / "platform.env.j2").read_text()
        block = parent[
            parent.index(DITTO_BEGIN) : parent.index(DITTO_END) + len(DITTO_END)
        ]
        for keep_newline in (False, True):
            for enabled in (False, True):
                with self.subTest(keep_newline=keep_newline, enabled=enabled):
                    env = Environment(
                        loader=FileSystemLoader(TEMPLATES),
                        trim_blocks=True,
                        keep_trailing_newline=keep_newline,
                        undefined=StrictUndefined,
                    )
                    env.filters.update(FilterModule().filters())
                    rendered = env.from_string(block).render(
                        platform_ditto_link_enabled=enabled,
                        platform_ditto_link_issuer="https://api.heyditto.ai",
                        platform_ditto_link_client_id="dittobench-0f6392",
                        platform_secrets={
                            "ditto_link_client_secret": "synthetic-secret"
                        },
                        platform_ditto_link_redirect_url="https://dittobench.ai/api/v1/miner-auth/ditto/callback",
                        platform_ditto_link_return_url="https://dittobench.ai/#/reviews",
                        platform_ditto_link_scopes=(
                            "openid email connection:github:read"
                        ),
                        platform_ditto_link_allow_spend_scope=False,
                        platform_ditto_callback_challenge_token="tok-123",
                    )
                    with tempfile.TemporaryDirectory() as directory:
                        fixture = Path(directory) / "platform.env"
                        fixture.write_text(rendered)
                        result = subprocess.run(
                            [
                                "bash",
                                "--noprofile",
                                "--norc",
                                "-euc",
                                '. "$1"; test "$DITTO_LINK_ENABLED" = "$2"; '
                                'test "$DITTO_LINK_CLIENT_ID" = dittobench-0f6392; '
                                'test "$DITTO_LINK_SCOPES" = '
                                '"openid email connection:github:read"; '
                                'test "$DITTO_LINK_ALLOW_SPEND_SCOPE" = false; '
                                'test "$DITTO_CALLBACK_CHALLENGE_TOKEN" = tok-123',
                                "platform-env-test",
                                str(fixture),
                                str(enabled).lower(),
                            ],
                            capture_output=True,
                            text=True,
                            timeout=5,
                        )
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
