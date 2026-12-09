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

    def test_paired_bridgepatcher_lookalike_issue_routes_from_primary_state_without_fallback(self) -> None:
        state_776 = {
            "repos": {
                "cook0001/patchcraft-diagnostics": {
                    "first_seen": "2026-12-07",
                    "last_seen": "2026-12-07",
                    "name": "cook0001/PatchCraft-Diagnostics",
                    "source": "impersonation",
                    "status": "⚠️ possible impersonation",
                    "what": (
                        "presents itself as the project in its name/description, README; "
                        "no; not a GitHub fork; owner account 2116 days old, last push 2026-12-06"
                    ),
                    "request": "— (report it: **Report repository** in its sidebar)",
                }
            },
            "sites": {},
            "articles": {},
            "dismissed": {
                "cook0001/old-companion": {
                    "name": "cook0001/Old-Companion",
                    "reason": "false positive (#990)",
                    "on": "2026-12-06",
                    "by": "label",
                    "lookalike": True,
                }
            },
        }
        body_952 = (
            "Repositories and websites that imitate the name are listed in #776.\n\n"
            "| Repository | Status | What we found | Rename request | License notice | First seen | Last seen |\n"
            "|---|---|---|---|---|---|---|\n"
            "| `cook0001/PatchCraft-Diagnostics` | ⚠️ possible impersonation | presents itself as the project in its name/description, README; no; not a GitHub fork; owner account 2116 days old, last push 2026-12-06 | — | — | 2026-12-07 | 2026-12-07 |\n"
            "\n<!-- bridgepatcher-lookalikes -->"
        )
        issues = [
            {
                "number": 776,
                "title": "Typosquatting",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/776",
                "body": f"<!-- bridgepatcher-tracker -->\n{_encode_state(state_776, prefix='tracker-state')}",
            },
            {
                "number": 952,
                "title": "Lookalikes",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
                "body": body_952,
            },
        ]
        matches = bw.extract_all_matches(issues)
        self.assertEqual(matches["source"], "state_json")
        self.assertEqual(list(matches["repos"].keys()), ["cook0001/PatchCraft-Diagnostics"])
        entry = matches["repos"]["cook0001/PatchCraft-Diagnostics"]
        self.assertEqual(entry["upstream_issue"], 952)
        self.assertEqual([i["number"] for i in matches["matched_issues"]], [952])
        self.assertEqual([i["number"] for i in matches["scanned_issues"]], [776, 952])
        self.assertIn("cook0001/Old-Companion", matches["handled"])
        self.assertEqual(matches["handled"]["cook0001/Old-Companion"]["upstream_issue"], 952)
        self.assertEqual(matches["handled"]["cook0001/Old-Companion"]["status"], "dismissed: false positive (#990)")

        overall, findings = bw.classify_repo_entry("cook0001/PatchCraft-Diagnostics", entry)
        self.assertEqual(overall, "known_false_positive")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0][0], "impersonation")
        self.assertEqual(findings[0][1], "known_false_positive")

        run_info = {
            "id": 47909829505,
            "run_number": 52,
            "workflow_name": "Impersonation watch",
            "workflow_path": ".github/workflows/impersonation-watch.yml",
            "head_sha": "b1f54a3f7ceb7bca80448d9729941e12ad206324",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/47909829505",
            "created_at": "2026-12-07T20:18:22Z",
            "updated_at": "2026-12-07T20:20:15Z",
            "conclusion": "success",
            "event": "schedule",
            "matched_via": "bot_comment_window",
        }
        body = bw.render_issue_body(matches, run_info, "c" * 64, "2026-12-07T23:00:00Z")
        self.assertIn("**Status:** Active false-positive listing", body)
        self.assertIn("**Extraction mode:** `state_json`", body)
        self.assertNotIn("Maintainer audit required", body)
        self.assertNotIn("Checks that passed cleanly", body)
        self.assertIn("impersonation_watch.py", body)
        self.assertIn("PatchCraft-Diagnostics-*-universal2.dmg", body)
        self.assertNotIn("OpenCore-Patcher.pkg", body)

        both_matches = {
            **matches,
            "repos": {
                **matches["repos"],
                "cook0001/OpenCore-Legacy-Patcher": {
                    "upstream_issue": 615,
                    "upstream_issue_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
                    "status": "active",
                    "malware": "malware found: release/a.zip: a.zip: This file is larger than 200 MB, so it couldn't be checked for malware.",
                },
            },
        }
        both_body = bw.render_issue_body(both_matches, run_info, "d" * 64, "2026-12-07T23:00:00Z")
        self.assertIn("PatchCraft-Diagnostics-*-universal2.dmg", both_body)
        self.assertIn("OpenCore-Patcher.pkg", both_body)

        cleared_body = bw.render_issue_body(
            {**matches, "repos": {}, "sites": {}, "matched_issues": []},
            run_info,
            "e" * 64,
            "2026-12-07T23:00:00Z",
        )
        self.assertIn("OpenCore-Patcher.pkg", cleared_body)
        self.assertNotIn("PatchCraft-Diagnostics-*-universal2.dmg", cleared_body)

    def test_paired_upstream_fork_issue_and_seen_filtering(self) -> None:
        state_615 = {
            "repos": {
                "cook0001/OpenCore-Legacy-Patcher": {
                    "fork": True,
                    "status": "🟢 active",
                    "malware": (
                        "malware found: release/a.zip: a.zip: This file is larger than 200 MB, "
                        "so it couldn't be checked for malware."
                    ),
                },
                "cook0001/Old-Resolved-Repo": {
                    "fork": False,
                    "status": "🟢 active · no longer matches",
                    "reasons": "former name",
                },
            },
            "sites": {
                "oclp.patchcraft.dev": {
                    "fork": True,
                    "status": "🟢 online",
                    "title": "OCLP · site of 'cook0001/OpenCore-Legacy-Patcher'",
                    "downloads": "github.com/cook0001",
                }
            },
            "seen": {
                "repos": ["cook0001/OpenCore-Legacy-Patcher"],
                "sites": ["oclp.patchcraft.dev"],
                "spam": [],
            },
        }
        body_954 = (
            "Sites and repositories that imitate the name are listed in #615.\n"
            "| `cook0001/OpenCore-Legacy-Patcher` | malicious |\n"
            "| `oclp.patchcraft.dev` | online |\n"
            "<!-- upstream-lookalike-tracker -->"
        )
        issues = [
            {
                "number": 615,
                "title": "Fake OCLP",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615",
                "body": f"<!-- upstream-typosquat-tracker -->\n{_encode_state(state_615, prefix='state')}",
            },
            {
                "number": 954,
                "title": "Lookalike forks",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/954",
                "body": body_954,
            },
        ]
        matches = bw.extract_all_matches(issues)
        self.assertEqual(matches["source"], "state_json")
        self.assertEqual(list(matches["repos"].keys()), ["cook0001/OpenCore-Legacy-Patcher"])
        self.assertEqual(matches["repos"]["cook0001/OpenCore-Legacy-Patcher"]["upstream_issue"], 954)
        self.assertEqual(matches["sites"]["oclp.patchcraft.dev"]["upstream_issue"], 954)
        self.assertIn("cook0001/Old-Resolved-Repo", matches["handled"])
        self.assertEqual([i["number"] for i in matches["matched_issues"]], [954])

    def test_companion_uncovered_row_still_triggers_markdown_fallback_audit(self) -> None:
        state_776 = {"repos": {}, "sites": {}, "articles": {}, "dismissed": {}}
        body_952 = (
            "| `cook0001/Uncovered-Repo` | ⚠️ possible impersonation | unlisted in state |\n"
            "<!-- bridgepatcher-lookalikes -->"
        )
        issues = [
            {
                "number": 776,
                "title": "Typosquatting",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/776",
                "body": f"<!-- bridgepatcher-tracker -->\n{_encode_state(state_776, prefix='tracker-state')}",
            },
            {
                "number": 952,
                "title": "Lookalikes",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
                "body": body_952,
            },
        ]
        matches = bw.extract_all_matches(issues)
        self.assertEqual(matches["source"], "markdown_fallback")
        self.assertIn("cook0001/Uncovered-Repo", matches["repos"])
        overall, findings = bw.classify_repo_entry("cook0001/Uncovered-Repo", matches["repos"]["cook0001/Uncovered-Repo"])
        self.assertEqual(overall, "needs_audit")
        self.assertEqual(findings[0][0], "markdown_table")

    def test_discover_upstream_issues_fetches_closed_primary_for_open_companion(self) -> None:
        companion_952 = {
            "number": 952,
            "title": "Lookalikes of BridgePatcher",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
            "body": "Repositories that imitate the name are listed in #776.\n<!-- bridgepatcher-lookalikes -->",
            "labels": [{"name": "bridgepatcher-lookalikes"}],
        }
        closed_primary_776 = {
            "number": 776,
            "state": "closed",
            "title": "Typosquatting",
            "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/776",
            "body": "<!-- bridgepatcher-tracker -->\n<!-- tracker-state:e30= -->",
            "labels": [{"name": "lookalike-tracker"}],
        }

        def fake_gh(method, path, token="", payload=None):
            if path.startswith("/search/issues"):
                return {"items": [companion_952]}
            if "creator=github-actions" in path:
                return [companion_952]
            if path == "/repos/bridgepatcher/BridgePatcher/issues/776":
                return closed_primary_776
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            issues = bw.discover_upstream_issues(token="tok")

        self.assertEqual([i["number"] for i in issues], [776, 952])

    def test_impersonation_and_tracker_schema_classification_boundaries(self) -> None:
        fp_overall, _ = bw.classify_repo_entry(
            "cook0001/PatchCraft-Diagnostics",
            {
                "source": "impersonation",
                "what": "presents itself as the project in its name/description, README; no; not a GitHub fork; owner account 2116 days old, last push 2026-12-06",
            },
        )
        self.assertEqual(fp_overall, "known_false_positive")

        for name, entry in (
            (
                "cook0001/BridgePatcher-Tools",
                {
                    "source": "impersonation",
                    "what": "presents itself as the project in its name/description; no; not a GitHub fork; owner account 100 days old",
                },
            ),
            (
                "cook0001/PatchCraft-Diagnostics",
                {
                    "source": "impersonation",
                    "what": "presents itself as the project in its name/description; yes, copied at 'abc123'; not a GitHub fork; owner account 100 days old",
                },
            ),
            (
                "cook0001/PatchCraft-Diagnostics",
                {
                    "source": "impersonation",
                    "what": "presents itself as the project in its name/description; no; not a GitHub fork; downloads outside GitHub: evil.example; owner account 100 days old",
                },
            ),
            (
                "cook0001/Some-Copy",
                {
                    "source": "typosquat",
                    "what": "likely unintentional: uses former name",
                },
            ),
            (
                "cook0001/Some-Copy",
                {
                    "license_ignored": "still breaks the license after 5 days",
                },
            ),
        ):
            overall, findings = bw.classify_repo_entry(name, entry)
            self.assertEqual(overall, "needs_audit", msg=(name, entry))
            self.assertTrue(findings)

    def test_digest_ignores_volatile_owner_age_and_last_push_but_tracks_what_changes(self) -> None:
        base = {
            "source": "state_json",
            "repos": {
                "cook0001/PatchCraft-Diagnostics": {
                    "upstream_issue": 952,
                    "status": "⚠️ possible impersonation",
                    "source": "impersonation",
                    "what": "presents itself as the project in its name/description, README; no; not a GitHub fork; owner account 2116 days old, last push 2026-12-06",
                }
            },
            "sites": {},
            "handled": {},
        }
        next_day = {
            **base,
            "repos": {
                "cook0001/PatchCraft-Diagnostics": {
                    **base["repos"]["cook0001/PatchCraft-Diagnostics"],
                    "what": "presents itself as the project in its name/description, README; no; not a GitHub fork; owner account 2117 days old, last push 2026-12-07",
                }
            },
        }
        changed = {
            **base,
            "repos": {
                "cook0001/PatchCraft-Diagnostics": {
                    **base["repos"]["cook0001/PatchCraft-Diagnostics"],
                    "what": "presents itself as the project in its name/description, README; no; not a GitHub fork; downloads outside GitHub: evil.example; owner account 2117 days old, last push 2026-12-07",
                }
            },
        }
        self.assertEqual(bw.compute_digest(base), bw.compute_digest(next_day))
        self.assertNotEqual(bw.compute_digest(base), bw.compute_digest(changed))

    def test_markdown_fallback_skips_collapsed_details_sections(self) -> None:
        body = (
            "### Repositories (0)\n"
            "None right now.\n\n"
            "<details><summary>Dismissed or handled (1)</summary>\n\n"
            "| Name | Why | Since |\n"
            "|---|---|---|\n"
            "| `cook0001/PatchCraft-Diagnostics` | false positive | 2026-12-07 |\n\n"
            "</details>\n"
        )
        matches = bw.extract_matches(body)
        self.assertEqual(matches["repos"], {})
        self.assertFalse(bw._has_matching_table_row(body, "cook0001", "patchcraft.dev"))

    def test_discover_latest_upstream_run_prefers_newest_bot_comment_across_issues(self) -> None:
        issues = [
            {"number": 615, "comments": 1, "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615"},
            {"number": 952, "comments": 1, "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952"},
        ]
        matches = {"matched_issues": [{"number": 615}, {"number": 952}]}

        def fake_gh(method, path, token="", payload=None):
            if "/issues/615/comments" in path:
                return [{
                    "user": {"type": "Bot", "login": "github-actions[bot]"},
                    "created_at": "2026-12-05T02:50:00Z",
                    "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/615#issuecomment-1",
                    "body": "cook0001 old listing",
                }]
            if "/issues/952/comments" in path:
                return [{
                    "user": {"type": "Bot", "login": "github-actions[bot]"},
                    "created_at": "2026-12-07T20:20:12Z",
                    "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952#issuecomment-2",
                    "body": "cook0001/PatchCraft-Diagnostics",
                }]
            if "/actions/runs?" in path and "2026-12-07" in path:
                return {
                    "workflow_runs": [{
                        "id": 47909829505,
                        "run_number": 52,
                        "name": "Impersonation watch",
                        "path": ".github/workflows/impersonation-watch.yml",
                        "head_sha": "b1f54a3f7ceb",
                        "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/47909829505",
                        "created_at": "2026-12-07T20:18:22Z",
                        "updated_at": "2026-12-07T20:20:15Z",
                        "conclusion": "success",
                        "status": "completed",
                        "event": "schedule",
                    }]
                }
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            run = bw.discover_latest_upstream_run(issues, matches, token="tok")

        self.assertEqual(run["id"], 47909829505)
        self.assertEqual(run["workflow_path"], ".github/workflows/impersonation-watch.yml")

    def test_upstream_resolved_checkmark_moves_repo_and_site_to_handled_and_routes_to_companion(self) -> None:
        resolved_status = (
            "✅ its README says it isn't affiliated with the project "
            "(“patchcraft diagnostics is an independent utility maintained by patchcraft”)"
        )
        state_776 = {
            "repos": {
                "cook0001/patchcraft-diagnostics": {
                    "first_seen": "2026-12-07",
                    "last_seen": "2026-12-09",
                    "resolved_since": "2026-12-09",
                    "name": "cook0001/PatchCraft-Diagnostics",
                    "source": "impersonation",
                    "status": resolved_status,
                    "what": (
                        "presents itself as the project in its name/description, README; "
                        "no; not a GitHub fork; owner account 2118 days old, last push 2026-12-06"
                    ),
                },
                "cook0001/old-typosquat": {
                    "name": "cook0001/Old-Typosquat",
                    "source": "typosquat",
                    "status": "✅ renamed to cook0001/Other-Tool",
                },
            },
            "sites": {
                "oclp.patchcraft.dev": {
                    "name": "oclp.patchcraft.dev",
                    "fork": True,
                    "status": "✅ a fork's site that deceives nobody",
                }
            },
            "articles": {},
            "dismissed": {},
        }
        body_952 = (
            "Repositories and websites that imitate the name are listed in #776.\n\n"
            "| Repository | Status | What we found | Rename request | License notice | First seen | Last seen |\n"
            "|---|---|---|---|---|---|---|\n"
            f"| `cook0001/PatchCraft-Diagnostics` | {resolved_status} | presents itself... | — | — | 2026-12-07 | 2026-12-09 |\n"
            "\n<!-- bridgepatcher-lookalikes -->"
        )
        issues = [
            {
                "number": 776,
                "title": "Typosquatting",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/776",
                "body": f"<!-- bridgepatcher-tracker -->\n{_encode_state(state_776, prefix='tracker-state')}",
            },
            {
                "number": 952,
                "title": "Lookalikes",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
                "body": body_952,
            },
        ]
        matches = bw.extract_all_matches(issues)
        self.assertEqual(matches["source"], "state_json")
        self.assertEqual(matches["repos"], {})
        self.assertEqual(matches["sites"], {})
        self.assertEqual(matches["matched_issues"], [])
        self.assertEqual(matches["handled"]["cook0001/PatchCraft-Diagnostics"]["upstream_issue"], 952)
        self.assertEqual(matches["handled"]["oclp.patchcraft.dev"]["upstream_issue"], 952)
        self.assertEqual(matches["handled"]["cook0001/Old-Typosquat"]["upstream_issue"], 776)

        body = bw.render_issue_body(matches, {}, bw.compute_digest(matches), "2026-12-09T09:17:00Z")
        self.assertIn("**Status:** Cleared (no longer listed)", body)
        self.assertIn("## Upstream Handled / Archived Entries", body)
        self.assertIn("`cook0001/PatchCraft-Diagnostics` (issue #952)", body)
        self.assertNotIn("Maintainer audit required", body)

    def test_markdown_fallback_treats_resolved_checkmark_row_as_handled(self) -> None:
        body = (
            "| Repository | Status | What we found |\n"
            "|---|---|---|\n"
            "| `cook0001/PatchCraft-Diagnostics` | ✅ its README says it isn't affiliated | old note |\n"
            "| `oclp.patchcraft.dev` | ✅ its site no longer serves a fake 404 | old note |\n"
            "| `cook0001/Active-Hit` | ⚠️ possible impersonation | active note |\n"
        )
        matches = bw.extract_matches(body)
        self.assertEqual(matches["source"], "markdown_fallback")
        self.assertEqual(list(matches["repos"].keys()), ["cook0001/Active-Hit"])
        self.assertEqual(matches["sites"], {})
        self.assertIn("cook0001/PatchCraft-Diagnostics", matches["handled"])
        self.assertIn("oclp.patchcraft.dev", matches["handled"])

    def test_discover_latest_upstream_run_matches_issue_update_window_when_resolved_without_comment(self) -> None:
        issues = [
            {
                "number": 952,
                "comments": 1,
                "updated_at": "2026-12-09T06:54:10Z",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
            }
        ]
        matches = {
            "matched_issues": [],
            "handled": {
                "cook0001/PatchCraft-Diagnostics": {
                    "upstream_issue": 952,
                    "status": "✅ its README says it isn't affiliated",
                }
            },
        }

        def fake_gh(method, path, token="", payload=None):
            if "/issues/952/comments" in path:
                return [{
                    "user": {"type": "Bot", "login": "github-actions[bot]"},
                    "created_at": "2026-12-07T20:20:12Z",
                    "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952#issuecomment-2",
                    "body": "cook0001/PatchCraft-Diagnostics",
                }]
            if "/actions/runs?" in path and "2026-12-09" in path:
                return {
                    "workflow_runs": [
                        {
                            "id": 999,
                            "run_number": 400,
                            "name": "Unrelated CI",
                            "path": ".github/workflows/ci.yml",
                            "head_sha": "111111111111",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/999",
                            "created_at": "2026-12-09T06:54:00Z",
                            "updated_at": "2026-12-09T06:54:11Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "push",
                        },
                        {
                            "id": 48300000000,
                            "run_number": 54,
                            "name": "Impersonation watch",
                            "path": ".github/workflows/impersonation-watch.yml",
                            "head_sha": "e65d138f0000",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/48300000000",
                            "created_at": "2026-12-09T06:53:05Z",
                            "updated_at": "2026-12-09T06:54:20Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "schedule",
                        },
                    ]
                }
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            run = bw.discover_latest_upstream_run(issues, matches, token="tok")

        self.assertEqual(run["id"], 48300000000)
        self.assertEqual(run["run_number"], 54)
        self.assertEqual(run["matched_via"], "issue_update_window")
        self.assertEqual(run["matched_comment_url"], "")

    def test_sync_issue_refreshes_already_cleared_issue_without_duplicate_comment(self) -> None:
        cleared_with_handled = {
            "source": "state_json",
            "repos": {},
            "sites": {},
            "handled": {
                "cook0001/PatchCraft-Diagnostics": {
                    "upstream_issue": 952,
                    "status": "✅ its README says it isn't affiliated",
                }
            },
            "scanned_issues": [{"number": 952, "title": "Lookalikes", "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952"}],
            "matched_issues": [],
        }
        cleared_empty = {
            **cleared_with_handled,
            "handled": {},
        }
        prev_digest = bw.compute_digest(cleared_with_handled)
        prev_body = bw.render_issue_body(cleared_with_handled, {}, prev_digest, "2026-12-09T09:17:00Z")
        existing = {"number": 8, "state": "open", "body": prev_body}
        calls = []

        def fake_gh(method, path, token="", payload=None):
            calls.append((method, path, payload))
            if method == "GET" and "/issues?" in path:
                return [existing]
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            res = bw.sync_issue(cleared_empty, {}, token="tok", dry_run=False, checked_at="2026-12-12T09:17:00Z")

        self.assertEqual(res["action"], "refresh_cleared")
        self.assertEqual(res["comment"], "")
        self.assertNotIn("Upstream Handled / Archived Entries", res["body"])
        self.assertEqual(len([m for m, _, _ in calls if m == "PATCH"]), 1)
        self.assertEqual(len([m for m, _, _ in calls if m == "POST"]), 0)

    def test_discover_latest_upstream_run_skips_skipped_issue_comment_runs(self) -> None:
        issues = [
            {
                "number": 952,
                "comments": 4,
                "updated_at": "2026-12-09T10:52:00Z",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
            }
        ]
        matches = {
            "matched_issues": [],
            "handled": {
                "cook0001/PatchCraft-Diagnostics": {
                    "upstream_issue": 952,
                    "status": "✅ handled: not an impersonation",
                }
            },
        }

        def fake_gh(method, path, token="", payload=None):
            if "/issues/952/comments" in path:
                return [{
                    "user": {"type": "Bot", "login": "github-actions[bot]"},
                    "created_at": "2026-12-07T20:20:12Z",
                    "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952#issuecomment-2",
                    "body": "cook0001/PatchCraft-Diagnostics",
                }]
            if "/actions/runs?" in path and "2026-12-09" in path:
                return {
                    "workflow_runs": [
                        {
                            "id": 48284439870,
                            "run_number": 978,
                            "name": "PR Malware Scan",
                            "path": ".github/workflows/malware-scan.yml",
                            "head_sha": "2f391dfbbfff",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/48284439870",
                            "created_at": "2026-12-09T10:45:40Z",
                            "updated_at": "2026-12-09T10:46:24Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "pull_request_target",
                        },
                        {
                            "id": 48285512187,
                            "run_number": 375,
                            "name": "Upstream typosquat watch",
                            "path": ".github/workflows/upstream-typosquat-watch.yml",
                            "head_sha": "e2bc746d7cab",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/48285512187",
                            "created_at": "2026-12-09T10:52:01Z",
                            "updated_at": "2026-12-09T10:52:02Z",
                            "conclusion": "skipped",
                            "status": "completed",
                            "event": "issue_comment",
                        },
                        {
                            "id": 48282423589,
                            "run_number": 55,
                            "name": "Impersonation watch",
                            "path": ".github/workflows/impersonation-watch.yml",
                            "head_sha": "e2bc746d7cab",
                            "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/48282423589",
                            "created_at": "2026-12-09T10:33:54Z",
                            "updated_at": "2026-12-09T10:34:45Z",
                            "conclusion": "success",
                            "status": "completed",
                            "event": "workflow_dispatch",
                        },
                    ]
                }
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            run = bw.discover_latest_upstream_run(issues, matches, token="tok")

        self.assertEqual(run["id"], 48282423589)
        self.assertEqual(run["run_number"], 55)
        self.assertEqual(run["conclusion"], "success")
        self.assertEqual(run["matched_via"], "issue_update_window")

    def test_workflow_discovery_skips_skipped_runs_when_outside_update_window(self) -> None:
        issues = [
            {
                "number": 952,
                "comments": 4,
                "updated_at": "2026-12-09T18:00:00Z",
                "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952",
            }
        ]
        matches = {
            "matched_issues": [],
            "handled": {
                "cook0001/PatchCraft-Diagnostics": {
                    "upstream_issue": 952,
                    "status": "✅ handled: not an impersonation",
                }
            },
        }

        def fake_gh(method, path, token="", payload=None):
            if "/issues/952/comments" in path:
                return [{
                    "user": {"type": "Bot", "login": "github-actions[bot]"},
                    "created_at": "2026-12-07T20:20:12Z",
                    "html_url": "https://github.com/bridgepatcher/BridgePatcher/issues/952#issuecomment-2",
                    "body": "cook0001/PatchCraft-Diagnostics",
                }]
            if "/actions/runs?" in path:
                return {"workflow_runs": []}
            if "/actions/workflows?per_page=100" in path:
                return {
                    "workflows": [
                        {"id": 1, "state": "active", "name": "Upstream typosquat watch", "path": ".github/workflows/upstream-typosquat-watch.yml"},
                        {"id": 2, "state": "active", "name": "Impersonation watch", "path": ".github/workflows/impersonation-watch.yml"},
                    ]
                }
            if "/actions/workflows/1/runs" in path:
                return {
                    "workflow_runs": [{
                        "id": 375,
                        "run_number": 375,
                        "head_sha": "e2bc746d7cab",
                        "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/375",
                        "created_at": "2026-12-09T18:00:01Z",
                        "updated_at": "2026-12-09T18:00:02Z",
                        "conclusion": "skipped",
                        "status": "completed",
                        "event": "issue_comment",
                    }]
                }
            if "/actions/workflows/2/runs" in path:
                return {
                    "workflow_runs": [{
                        "id": 48282423589,
                        "run_number": 55,
                        "head_sha": "e2bc746d7cab",
                        "html_url": "https://github.com/bridgepatcher/BridgePatcher/actions/runs/48282423589",
                        "created_at": "2026-12-09T10:33:54Z",
                        "updated_at": "2026-12-09T10:34:45Z",
                        "conclusion": "success",
                        "status": "completed",
                        "event": "workflow_dispatch",
                    }]
                }
            return {}

        with patch.object(bw, "gh_request", side_effect=fake_gh):
            run = bw.discover_latest_upstream_run(issues, matches, token="tok")

        self.assertEqual(run["id"], 48282423589)
        self.assertEqual(run["run_number"], 55)
        self.assertEqual(run["matched_via"], "workflow_discovery")


if __name__ == "__main__":
    unittest.main()
