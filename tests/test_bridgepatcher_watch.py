import base64
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / ".github" / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import bridgepatcher_watch as bw  # noqa: E402


def _encode_state(state: dict, prefix: str = "state") -> str:
    payload = base64.b64encode(json.dumps(state).encode("utf-8")).decode("ascii")
    return f"header\n<!-- {prefix}:{payload} -->\nfooter"


class BridgePatcherWatchTests(unittest.TestCase):
    def test_resolve_owner_prefix_precedence(self) -> None:
        self.assertEqual(bw.resolve_owner_prefix({"MONITOR_OWNER": "CustomUser"}, "other/Repo"), "customuser")
        self.assertEqual(bw.resolve_owner_prefix({"GITHUB_REPOSITORY_OWNER": "Cook0001"}, "other/Repo"), "cook0001")
        self.assertEqual(bw.resolve_owner_prefix({}, "ForkOwner/OpenCore-Legacy-Patcher"), "forkowner")

    def test_extract_matches_decodes_state_and_tracker_state(self) -> None:
        state_615 = {
            "repos": {
                "cook0001/OpenCore-Legacy-Patcher": {
                    "status": "listed",
                    "malware": (
                        "malware found: release/3-OpenCore-Patcher-OCPBP.app.zip: "
                        "3-OpenCore-Patcher-OCPBP.app.zip: This file is larger than 200 MB, "
                        "so it couldn't be checked for malware."
                    ),
                    "fake_version": "its release `diagnostics-v1.0.3` claims version diagnostics-v1.0.3",
                    "last_seen": "2026-12-05",
                },
                "otheruser/OpenCore-Legacy-Patcher": {
                    "status": "listed",
                    "malware": "ClamAV: bad",
                },
            },
            "sites": {
                "oclp.patchcraft.dev": {
                    "status": "online",
                    "title": "OCLP — oclp.patchcraft.dev · site of 'cook0001/OpenCore-Legacy-Patcher'",
                    "downloads": "github.com/cook0001",
                    "last_seen": "2026-12-05",
                },
                "patchcraft.dev": {"status": "online", "title": "PatchCraft", "downloads": "none"},
                "evil-patchcraft.dev": {"status": "online", "title": "Unrelated"},
            },
            "handled": {
                "cook0001/Old-Fork": {"status": "deleted", "kind": "repos"},
                "unrelated/Repo": {"status": "deleted", "kind": "repos"},
            },
        }
        state_776 = {
            "repos": {"cook0001/T2-OCLP-RnD": {"status": "listed", "reasons": "custom"}},
            "sites": {},
        }
        issues = [
            {
                "number": 615,
                "title": "Fake OCLP",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
                "body": _encode_state(state_615, prefix="state"),
            },
            {
                "number": 776,
                "title": "Fake BridgePatcher",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/776",
                "body": f"<!-- bridgepatcher-tracker -->\n{_encode_state(state_776, prefix='tracker-state')}",
            },
        ]
        matches = bw.extract_all_matches(issues)
        self.assertEqual(matches["source"], "state_json")
        self.assertEqual(
            list(matches["repos"].keys()),
            ["cook0001/OpenCore-Legacy-Patcher", "cook0001/T2-OCLP-RnD"],
        )
        self.assertEqual(matches["repos"]["cook0001/OpenCore-Legacy-Patcher"]["upstream_issue"], 615)
        self.assertEqual(matches["repos"]["cook0001/T2-OCLP-RnD"]["upstream_issue"], 776)
        self.assertEqual(list(matches["sites"].keys()), ["oclp.patchcraft.dev", "patchcraft.dev"])
        self.assertEqual(list(matches["handled"].keys()), ["cook0001/Old-Fork"])
        self.assertEqual([i["number"] for i in matches["matched_issues"]], [615, 776])

    def test_extract_matches_markdown_fallback(self) -> None:
        body = (
            "| Site | Status |\n"
            "|---|---|\n"
            "| `oclp.patchcraft.dev` | online |\n"
            "| `cook0001/OpenCore-Legacy-Patcher` | malicious |\n"
            "| `someone/else` | malicious |\n"
        )
        matches = bw.extract_matches(body)
        self.assertEqual(matches["source"], "markdown_fallback")
        self.assertIn("cook0001/OpenCore-Legacy-Patcher", matches["repos"])
        self.assertIn("oclp.patchcraft.dev", matches["sites"])

    def test_discover_upstream_issues_filters_non_trackers_and_keeps_open_bot_trackers(self) -> None:
        tracker_615 = {
            "number": 615,
            "title": "Fake OCLP",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
            "body": "<!-- state:e30= -->",
            "labels": [{"name": "upstream-typosquat"}],
        }
        tracker_776 = {
            "number": 776,
            "title": "Fake BridgePatcher",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/776",
            "body": "<!-- bridgepatcher-tracker -->\n<!-- tracker-state:e30= -->",
            "labels": [{"name": "lookalike-tracker"}],
        }
        boot_check_928 = {
            "number": 928,
            "title": "OpenCore check: main",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/928",
            "body": "Cook0001 mentioned in boot check prose without tracker marker",
            "labels": [],
        }
        pr_hit = {
            "number": 999,
            "title": "PR",
            "pull_request": {"url": "..."},
            "body": "<!-- state:e30= -->",
        }

        def fake_gh(method, path, token="", payload=None):
            if path.startswith("/search/issues"):
                return {"items": [tracker_615, boot_check_928, pr_hit]}
            if "creator=github-actions" in path:
                return [boot_check_928, tracker_776, tracker_615]
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            issues = bw.discover_upstream_issues(token="tok")

        self.assertEqual([i["number"] for i in issues], [615, 776])

    def test_discover_latest_upstream_run_matches_renamed_workflow_by_comment_window(self) -> None:
        issues = [{"number": 888, "comments": 2, "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/888"}]
        matches = {"matched_issues": [{"number": 888}]}

        def fake_gh(method, path, token="", payload=None):
            if "/issues/888/comments" in path:
                return [
                    {
                        "user": {"type": "User", "login": "cook0001"},
                        "created_at": "2026-12-05T03:00:00Z",
                        "body": "why?",
                    },
                    {
                        "user": {"type": "Bot", "login": "github-actions[bot]"},
                        "created_at": "2026-12-05T02:50:07Z",
                        "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/888#issuecomment-1",
                        "body": "new repository `cook0001/OpenCore-Legacy-Patcher`",
                    },
                ]
            if "/actions/runs?" in path:
                return {
                    "workflow_runs": [
                        {
                            "id": 111,
                            "run_number": 9,
                            "name": "Unrelated CI",
                            "path": ".github/workflows/ci.yml",
                            "head_sha": "aaaaaaaaaaaaaaaa",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/111",
                            "created_at": "2026-12-05T02:00:00Z",
                            "updated_at": "2026-12-05T02:10:00Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "push",
                        },
                        {
                            "id": 222,
                            "run_number": 55,
                            "name": "Renamed Fork Checker",
                            "path": ".github/workflows/renamed-scanner.yml",
                            "head_sha": "bbbbbbbbbbbbbbbb",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/222",
                            "created_at": "2026-12-05T01:56:33Z",
                            "updated_at": "2026-12-05T02:50:12Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "schedule",
                        },
                    ]
                }
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            run = bw.discover_latest_upstream_run(issues, matches, token="tok")

        self.assertEqual(run["id"], 222)
        self.assertEqual(run["workflow_path"], ".github/workflows/renamed-scanner.yml")
        self.assertEqual(run["matched_via"], "bot_comment_window")

    def test_discover_latest_upstream_run_workflow_fallback(self) -> None:
        issues = [{"number": 888, "comments": 0}]
        matches = {"matched_issues": []}

        def fake_gh(method, path, token="", payload=None):
            if "/issues/888/comments" in path:
                return []
            if "/actions/workflows?per_page=100" in path:
                return {
                    "workflows": [
                        {"id": 1, "name": "Typosquat PR gate", "path": ".github/workflows/typosquat-pr-gate.yml", "state": "active"},
                        {"id": 2, "name": "Renamed Lookalike Scanner", "path": ".github/workflows/lookalike-v2.yml", "state": "active"},
                    ]
                }
            if "/actions/workflows/2/runs" in path:
                return {
                    "workflow_runs": [
                        {
                            "id": 333,
                            "run_number": 12,
                            "name": "Renamed Lookalike Scanner",
                            "path": ".github/workflows/lookalike-v2.yml",
                            "head_sha": "cccccccccccccccc",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/333",
                            "created_at": "2026-12-05T05:00:00Z",
                            "updated_at": "2026-12-05T05:10:00Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "schedule",
                        }
                    ]
                }
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            run = bw.discover_latest_upstream_run(issues, matches, token="tok")

        self.assertEqual(run["id"], 333)
        self.assertEqual(run["matched_via"], "workflow_discovery")

    def test_classification_rules(self) -> None:
        overall, findings = bw.classify_repo_entry(
            "cook0001/OpenCore-Legacy-Patcher",
            {
                "malware": (
                    "malware found: release/a.zip: a.zip: This file is larger than 200 MB, "
                    "so it couldn't be checked for malware."
                ),
                "fake_version": "its release `diagnostics-v1.0.3` claims version diagnostics-v1.0.3",
                "version_jump": "its releases jump from version diagnostics-v1.0.3 to 3.0.0",
            },
        )
        self.assertEqual(overall, "known_false_positive")
        cats = {field: cat for field, cat, _, _ in findings}
        self.assertEqual(cats["malware"], "known_scanner_bug")
        self.assertEqual(cats["fake_version"], "known_false_positive")
        self.assertEqual(cats["version_jump"], "known_false_positive")

        audit_overall, audit_findings = bw.classify_repo_entry(
            "cook0001/OpenCore-Legacy-Patcher",
            {
                "malware": (
                    "malware found: release/a.zip: a.zip: This file is larger than 200 MB, "
                    "so it couldn't be checked for malware.; ClamAV: code/x.py: Win.Test"
                ),
            },
        )
        self.assertEqual(audit_overall, "needs_audit")
        self.assertEqual(audit_findings[0][1], "needs_audit")

        self.assertEqual(
            bw.classify_site_entry(
                "oclp.patchcraft.dev",
                {"title": "OCLP · site of 'cook0001/OpenCore-Legacy-Patcher'"},
            )[0],
            "knock_on_site",
        )
        self.assertEqual(
            bw.classify_site_entry("oclp.patchcraft.dev", {"title": "Direct hit"})[0],
            "needs_audit",
        )

    def test_digest_ignores_last_seen_and_tracks_real_changes(self) -> None:
        m1 = {
            "source": "state_json",
            "repos": {"cook0001/OpenCore-Legacy-Patcher": {"upstream_issue": 615, "status": "malicious", "malware": "big", "last_seen": "2026-12-05"}},
            "sites": {"oclp.patchcraft.dev": {"upstream_issue": 615, "status": "online", "title": "OCLP", "downloads": "github.com/cook0001", "last_seen": "2026-12-05"}},
            "handled": {},
        }
        m2 = {
            "source": "state_json",
            "repos": {"cook0001/OpenCore-Legacy-Patcher": {"upstream_issue": 615, "status": "malicious", "malware": "big", "last_seen": "2026-12-06"}},
            "sites": {"oclp.patchcraft.dev": {"upstream_issue": 615, "status": "online", "title": "OCLP", "downloads": "github.com/cook0001", "last_seen": "2026-12-06"}},
            "handled": {},
        }
        m3 = {
            "source": "state_json",
            "repos": {"cook0001/OpenCore-Legacy-Patcher": {"upstream_issue": 700, "status": "malicious", "malware": "big", "last_seen": "2026-12-06"}},
            "sites": m2["sites"],
            "handled": {},
        }
        self.assertEqual(bw.compute_digest(m1), bw.compute_digest(m2))
        self.assertNotEqual(bw.compute_digest(m2), bw.compute_digest(m3))

    def test_sync_issue_keeps_issue_open_when_cleared(self) -> None:
        active_matches = {
            "source": "state_json",
            "repos": {"cook0001/OpenCore-Legacy-Patcher": {"upstream_issue": 615, "status": "malicious", "malware": "malware found: x: x: This file is larger than 200 MB, so it couldn't be checked for malware."}},
            "sites": {},
            "handled": {},
            "scanned_issues": [{"number": 615, "title": "Fake OCLP", "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615"}],
            "matched_issues": [{"number": 615, "title": "Fake OCLP", "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615"}],
        }
        old_digest = bw.compute_digest(active_matches)
        cleared_matches = {
            "source": "state_json",
            "repos": {},
            "sites": {},
            "handled": {},
            "scanned_issues": [{"number": 615, "title": "Fake OCLP", "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615"}],
            "matched_issues": [],
        }
        run_info = {
            "id": 47464496266,
            "run_number": 172,
            "workflow_name": "Upstream typosquat watch",
            "workflow_path": ".github/workflows/upstream-typosquat-watch.yml",
            "head_sha": "c5c5f5f96873",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/47464496266",
            "created_at": "2026-12-05T01:56:33Z",
            "updated_at": "2026-12-05T02:50:12Z",
            "conclusion": "success",
            "event": "schedule",
            "matched_via": "bot_comment_window",
        }
        existing = {
            "number": 42,
            "state": "open",
            "body": f"{bw.TRACKER_MARKER}\n<!-- bridgepatcher-watch-digest:{old_digest} -->\nold body",
        }
        calls = []

        def fake_gh(method, path, token="", payload=None):
            calls.append((method, path, payload))
            if method == "GET" and "/issues?" in path:
                return [existing]
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            res = bw.sync_issue(cleared_matches, run_info, token="tok", dry_run=False, checked_at="2026-12-05T12:00:00Z")

        self.assertEqual(res["action"], "cleared")
        self.assertIn("Cleared (no longer listed)", res["body"])
        self.assertIn("remains open as a permanent transparency record", res["comment"])
        patch_calls = [p for m, _, p in calls if m == "PATCH"]
        self.assertEqual(len(patch_calls), 1)
        self.assertNotIn("state", patch_calls[0])

    def test_verbose_root_cause_breakdown_and_change_comment(self) -> None:
        matches = {
            "source": "state_json",
            "repos": {
                "cook0001/OpenCore-Legacy-Patcher": {
                    "upstream_issue": 615,
                    "upstream_issue_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
                    "status": "active",
                    "malware": (
                        "malware found: release/3-OpenCore-Patcher-OCPBP.app.zip: "
                        "3-OpenCore-Patcher-OCPBP.app.zip: This file is larger than 200 MB, "
                        "so it couldn't be checked for malware."
                    ),
                    "fake_version": "its release `diagnostics-v1.0.3` claims version diagnostics-v1.0.3, but the code it ships is version 3.0.0",
                    "version_jump": "its releases jump from version diagnostics-v1.0.3 to 3.0.0-rc.5-patchcraft.3-ocpbp.1",
                    "reasons": "combined",
                    "release_assets": {"pkg1": "", "zip1": None},
                }
            },
            "sites": {
                "oclp.patchcraft.dev": {
                    "upstream_issue": 615,
                    "upstream_issue_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
                    "status": "online",
                    "title": "OCLP · site of 'cook0001/OpenCore-Legacy-Patcher'",
                    "downloads": "github.com/cook0001",
                    "report": {"registrar": "CloudFlare, Inc."},
                }
            },
            "handled": {},
            "scanned_issues": [{"number": 615, "title": "Fake OCLP", "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615"}],
            "matched_issues": [{"number": 615, "title": "Fake OCLP", "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615"}],
        }
        run_info = {
            "id": 47464496266,
            "run_number": 172,
            "workflow_name": "Upstream typosquat watch",
            "workflow_path": ".github/workflows/upstream-typosquat-watch.yml",
            "head_sha": "c5c5f5f96873ff0acaf639ffc56d7ae93954c286",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/47464496266",
            "created_at": "2026-12-05T01:56:33Z",
            "updated_at": "2026-12-05T02:50:12Z",
            "conclusion": "success",
            "event": "schedule",
            "matched_via": "bot_comment_window",
        }
        body = bw.render_issue_body(matches, run_info, "a" * 64, "2026-12-05T13:50:00Z")
        self.assertIn("## Detailed Root-Cause Breakdown", body)
        self.assertIn("`unreleased_version`, `fake_release`, `misleading_readme`, `fake_404`", body)
        self.assertIn("1 app package(s) verified clean against tag & commit tree (`fake_release` passed); 1 non-app archive(s) confirmed to contain no `.app` bundle", body)
        self.assertIn("https://github.com/bridgepatcher/BridgePatcher/blob/c5c5f5f96873ff0acaf639ffc56d7ae93954c286/.github/scripts/malware_tree_scan.js", body)
        self.assertIn("https://github.com/bridgepatcher/BridgePatcher/blob/c5c5f5f96873ff0acaf639ffc56d7ae93954c286/.github/scripts/typosquat_watch.py", body)
        self.assertIn("MAX_ARCHIVE_BYTES", body)
        self.assertIn("Abuse-contact disclosure", body)

        comment = bw.render_change_comment("update", matches, run_info, None, "a" * 64)
        self.assertIn("`malware` (`known_scanner_bug`)", comment)
        self.assertIn("`fake_version` (`known_false_positive`)", comment)
        self.assertIn("`oclp.patchcraft.dev`", comment)

        audit_matches = {
            **matches,
            "repos": {
                "cook0001/OpenCore-Legacy-Patcher": {
                    "upstream_issue": 615,
                    "upstream_issue_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
                    "status": "active",
                    "malware": "malware found: ClamAV: code/foo.py: Win.Test",
                }
            },
        }
        audit_body = bw.render_issue_body(audit_matches, run_info, "b" * 64, "2026-12-05T13:50:00Z")
        self.assertIn("Maintainer audit required", audit_body)
        self.assertIn("**Action required:**", audit_body)
        self.assertIn("ClamAV: code/foo.py: Win.Test", audit_body)


if __name__ == "__main__":
    unittest.main()
