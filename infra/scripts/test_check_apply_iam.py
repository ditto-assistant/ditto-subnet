import unittest

from check_apply_iam import check


def change(kind, actions, mode="managed"):
    return {"type": kind, "mode": mode, "change": {"actions": actions}}


class ApplyGuard(unittest.TestCase):
    def test_routine(self):
        check(
            {
                "format_version": "1.2",
                "complete": False,
                "resource_changes": [
                    change("google_compute_disk", ["create"]),
                    change("google_project_iam_member", ["no-op"]),
                    change("google_service_account", ["read"], "data"),
                ],
            }
        )

    def test_mixed(self):
        for kind in (
            "google_project_iam_custom_role",
            "google_service_account",
            "google_service_account_iam_member",
            "google_project_iam_member",
            "google_iam_workload_identity_pool_provider",
            "google_secret_manager_secret_iam_member",
        ):
            for actions in (["create"], ["delete"], ["update"], ["delete", "create"]):
                with (
                    self.subTest(kind=kind, actions=actions),
                    self.assertRaises(ValueError),
                ):
                    check(
                        {
                            "format_version": "1.2",
                            "complete": False,
                            "resource_changes": [
                                change("google_compute_disk", ["update"]),
                                change(kind, actions),
                            ],
                        }
                    )

    def test_incomplete(self):
        for extra in (
            {"deferred_changes": [{}]},
            {"errored": True},
            {"format_version": "2.0"},
        ):
            with self.assertRaises(ValueError):
                check(
                    {
                        "format_version": "1.2",
                        "complete": False,
                        "resource_changes": [],
                        **extra,
                    }
                )


if __name__ == "__main__":
    unittest.main()
