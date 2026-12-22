#!/usr/bin/env python3
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import production_reconcile as pr

NOW = datetime(2026, 9, 28, 16, 0, tzinfo=timezone.utc)


def clean_snapshot():
    return {
        "members": [
            {"phone": "+15025551212", "name": "Jordan", "lastName": "Smith", "zipCode": "40205",
             "status": "APPROVED", "smsOptIn": True, "invitedCount": 1, "confirmedCount": 1,
             "attendedCount": 1, "noShowCount": 0},
        ],
        "events": [
            {"eventId": "current", "activeEventSlug": "party", "active": True},
            {"eventId": "party", "event_status": "LIVE", "active": True, "confirmedHeadcount": 2,
             "deliveredCount": 1},
        ],
        "invites": [
            {"eventId": "party", "phone": "+15025551212", "status": "ATTENDED", "attendedAt": "2026-09-28T15:00:00+00:00",
             "plusOneName": "Taylor", "plusOneAttendedAt": "2026-09-28T15:05:00+00:00", "deliveredAt": "2026-09-27T12:00:00+00:00"},
        ],
        "jobs": [],
        "checkins": [
            {"eventId": "party", "phone": "+15025551212", "checkedInAt": "2026-09-28T15:00:00+00:00"},
            {"eventId": "party", "phone": "PLUSONE#+15025551212", "sponsorPhone": "+15025551212", "guestType": "PLUS_ONE", "checkedInAt": "2026-09-28T15:05:00+00:00"},
        ],
        "pending_approvals": [],
    }


class ReconcileContract(unittest.TestCase):
    def test_clean_snapshot_has_no_findings(self):
        report = pr.reconcile(clean_snapshot(), now=NOW)
        self.assertEqual(report["summary"], {"errors": 0, "warnings": 0, "findings": 0, "clean": True})
        self.assertTrue(report["readOnly"])

    def test_detects_sms_consent_conflict_without_exposing_full_phone(self):
        snap = clean_snapshot()
        snap["members"][0]["optOut"] = True
        snap["members"][0]["optOutAt"] = "2026-09-20T12:00:00+00:00"
        report = pr.reconcile(snap, now=NOW)
        finding = next(f for f in report["findings"] if f["code"] == "MEMBER_CONSENT_CONFLICT")
        self.assertNotIn("+15025551212", finding["entity"])
        self.assertTrue(finding["entity"].endswith("...1212"))

    def test_detects_stale_pending_approval(self):
        snap = clean_snapshot()
        snap["pending_approvals"] = [{"hostPhone": "+15025550000", "memberPhone": "+15025551212"}]
        report = pr.reconcile(snap, now=NOW)
        self.assertIn("APPROVAL_STALE", {f["code"] for f in report["findings"]})

    def test_detects_event_pointer_and_multiple_live_drift(self):
        snap = clean_snapshot()
        snap["events"].append({"eventId": "party-2", "event_status": "LIVE", "active": True})
        snap["events"][0]["activeEventSlug"] = "missing"
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertIn("EVENT_MULTIPLE_LIVE", codes)
        self.assertIn("EVENT_MULTIPLE_ACTIVE", codes)
        self.assertIn("EVENT_POINTER_MISSING_TARGET", codes)

    def test_detects_retired_inviting_state(self):
        snap = clean_snapshot()
        snap["events"][1]["event_status"] = "INVITING"
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertIn("EVENT_RETIRED_INVITING", codes)

    def test_detects_finalized_unsettled_member_and_plus_one(self):
        snap = clean_snapshot()
        snap["events"][1]["attendanceFinalized"] = True
        snap["events"][1]["confirmedHeadcount"] = 2
        snap["invites"][0].update({"status": "CONFIRMED", "plusOneName": "Taylor"})
        snap["invites"][0].pop("attendedAt", None)
        snap["invites"][0].pop("plusOneAttendedAt", None)
        snap["checkins"] = []
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertIn("FINALIZED_UNRESOLVED_CONFIRMED", codes)
        self.assertIn("FINALIZED_UNRESOLVED_PLUS_ONE", codes)

    def test_detects_attendance_and_plus_one_contradictions(self):
        snap = clean_snapshot()
        inv = snap["invites"][0]
        inv["status"] = "NO_SHOW"
        inv["noShowAt"] = "2026-09-28T15:00:00+00:00"
        inv["plusOneNoShowAt"] = "2026-09-28T15:06:00+00:00"
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertIn("NOSHOW_ATTENDANCE_CONTRADICTION", codes)
        self.assertIn("PLUS_ONE_ATTENDANCE_CONTRADICTION", codes)
        self.assertIn("PLUS_ONE_NOSHOW_HAS_CHECKIN", codes)

    def test_detects_stuck_invite_job(self):
        snap = clean_snapshot()
        snap["jobs"] = [{"jobId": "job-123", "status": "PROCESSING", "updatedAt": "2026-09-28T14:00:00+00:00", "invitesWritten": 0, "smsSent": 0}]
        report = pr.reconcile(snap, now=NOW)
        finding = next(f for f in report["findings"] if f["code"] == "INVITE_JOB_STUCK")
        self.assertEqual(finding["details"]["ageMinutes"], 120)

    def test_detects_counter_drift(self):
        snap = clean_snapshot()
        snap["members"][0]["attendedCount"] = 0
        snap["events"][1]["confirmedHeadcount"] = 7
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertIn("MEMBER_COUNTER_UNDERCOUNT", codes)
        self.assertIn("EVENT_HEADCOUNT_DRIFT", codes)

    def test_deleted_member_is_a_valid_tombstone_status(self):
        snap = clean_snapshot()
        snap["members"][0] = {"phone": "+15025551212", "status": "DELETED"}
        snap["invites"][0]["status"] = "DELETED"
        snap["checkins"] = []
        snap["events"][1]["confirmedHeadcount"] = 0
        snap["events"][1]["deliveredCount"] = 1
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertNotIn("MEMBER_INVALID_STATUS", codes)

    def test_expired_approval_row_is_stale_even_while_member_is_pending(self):
        snap = clean_snapshot()
        snap["members"][0].update({"status": "PENDING", "pendingExpiresAt": "2026-12-01T00:00:00+00:00"})
        snap["pending_approvals"] = [{
            "hostPhone": "+15025550000", "memberPhone": "+15025551212",
            "expiresAt": int(NOW.timestamp()) - 1,
        }]
        finding = next(f for f in pr.reconcile(snap, now=NOW)["findings"] if f["code"] == "APPROVAL_STALE")
        self.assertTrue(finding["details"]["approvalExpired"])

    def test_lifetime_counter_above_surviving_history_is_not_false_positive(self):
        snap = clean_snapshot()
        snap["members"][0].update({"invitedCount": 20, "confirmedCount": 15, "attendedCount": 10, "noShowCount": 2})
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertNotIn("MEMBER_COUNTER_UNDERCOUNT", codes)

    def test_old_attendance_does_not_require_expired_90_day_checkin_row(self):
        snap = clean_snapshot()
        snap["invites"][0]["attendedAt"] = "2026-01-01T12:00:00+00:00"
        snap["invites"][0]["plusOneAttendedAt"] = "2026-01-01T12:05:00+00:00"
        snap["checkins"] = []
        codes = {f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]}
        self.assertNotIn("ATTENDED_MISSING_CHECKIN", codes)
        self.assertNotIn("PLUS_ONE_ATTENDED_MISSING_CHECKIN", codes)

    def test_consent_report_includes_both_findings_in_order(self):
        snap = clean_snapshot()
        snap["members"][0]["optOut"] = "yes"
        self.assertEqual(pr.reconcile(snap, now=NOW), {
            "generatedAt": "2026-09-28T16:00:00+00:00", "readOnly": True,
            "tableCounts": {"members": 1, "events": 2, "invites": 1, "jobs": 0, "checkins": 2, "pendingApprovals": 0},
            "summary": {"errors": 1, "warnings": 1, "findings": 2, "clean": False},
            "findings": [
                {"severity": "ERROR", "code": "MEMBER_CONSENT_CONFLICT", "entity": "phone:8bdea123:...1212",
                 "message": "Member is simultaneously opted out and SMS opted in.", "details": {}},
                {"severity": "WARN", "code": "MEMBER_OPTOUT_MISSING_TIMESTAMP", "entity": "phone:8bdea123:...1212",
                 "message": "Opted-out member has no optOutAt timestamp.", "details": {}},
            ],
        })

    def test_duplicate_identity_lists_distinct_nonempty_phones_in_sorted_order(self):
        snap = clean_snapshot()
        member = snap["members"][0]
        snap["members"].extend([dict(member), dict(member, phone=""), dict(member, phone="+15025550001")])
        findings = pr.reconcile(snap, now=NOW)["findings"]
        self.assertEqual([f["code"] for f in findings], ["MEMBER_POSSIBLE_DUPLICATE_IDENTITY"])
        self.assertEqual(findings[0]["details"], {
            "zipCode": "40205", "phones": ["phone:5ba05a2c:...0001", "phone:8bdea123:...1212"], "count": 2,
        })

    def test_finalized_findings_count_each_event_and_invite_row(self):
        snap = clean_snapshot()
        event = snap["events"][1]
        event["attendanceFinalized"] = True
        snap["events"].extend([dict(event), dict(event, attendanceFinalized=False)])
        invite = snap["invites"][0]
        invite.update(status="CONFIRMED", plusOneAttendedAt=None)
        snap["invites"].extend([dict(invite), dict(invite, status="DECLINED"), dict(invite, eventId="current")])
        codes = [f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]]
        self.assertEqual(codes.count("FINALIZED_UNRESOLVED_CONFIRMED"), 4)
        self.assertEqual(codes.count("FINALIZED_UNRESOLVED_PLUS_ONE"), 6)

    def test_approval_expiry_distinguishes_numeric_zero_and_string_zero(self):
        snap = clean_snapshot()
        member = snap["members"][0]
        member.update(status="PENDING", pendingExpiresAt=NOW)
        approval = {"memberPhone": member["phone"]}
        snap["pending_approvals"] = [approval] + [
            dict(approval, expiresAt=value) for value in (0, "0", "invalid", int(NOW.timestamp()))
        ]
        findings = pr.reconcile(snap, now=NOW)["findings"]
        stale = [f["details"] for f in findings if f["code"] == "APPROVAL_STALE"]
        self.assertEqual(stale, [
            {"memberStatus": "PENDING", "memberExpired": True, "approvalExpired": expired}
            for expired in (False, False, True, False, True)
        ])

    def test_checkin_and_job_age_thresholds_are_inclusive(self):
        snap = clean_snapshot()
        snap["checkins"] = []
        for seconds in (0, 1):
            with self.subTest(seconds=seconds):
                attended = NOW - timedelta(days=91, seconds=seconds)
                snap["invites"][0].update(attendedAt=attended, plusOneAttendedAt=attended,
                                          jobId="missing", createdAt=NOW - timedelta(days=31, seconds=seconds))
                snap["jobs"] = [{"jobId": "open", "status": "QUEUED",
                                 "updatedAt": NOW - timedelta(minutes=30) + timedelta(seconds=seconds)}]
                codes = [f["code"] for f in pr.reconcile(snap, now=NOW)["findings"]]
                self.assertEqual(codes, [] if seconds else [
                    "ATTENDED_MISSING_CHECKIN", "INVITE_JOB_STUCK",
                    "PLUS_ONE_ATTENDED_MISSING_CHECKIN", "RECENT_INVITE_JOB_MISSING",
                ])

    def test_excluded_job_kinds_still_satisfy_invite_references(self):
        snap = clean_snapshot()
        snap["invites"][0].update(jobId="job", invitedAt=NOW)
        for kind in ("PREVIEW_LOCK", "ACCESS_REPLY_LIMIT", "INBOUND_RECEIPT"):
            with self.subTest(kind=kind):
                snap["jobs"] = [{"jobId": "job", "kind": kind, "status": "QUEUED",
                                 "updatedAt": NOW - timedelta(hours=1), "invitesWritten": 0}]
                self.assertEqual(pr.reconcile(snap, now=NOW)["findings"], [])

    def test_counter_findings_keep_field_order_and_zero_lower_bounds(self):
        snap = clean_snapshot()
        snap["members"][0].update(invitedCount=0, confirmedCount=0, attendedCount=0, noShowCount=-1)
        findings = pr.reconcile(snap, now=NOW)["findings"]
        self.assertEqual([f["details"] for f in findings], [
            {"field": "invitedCount", "stored": 0, "minimumDerived": 1},
            {"field": "confirmedCount", "stored": 0, "minimumDerived": 1},
            {"field": "attendedCount", "stored": 0, "minimumDerived": 1},
            {"field": "noShowCount", "stored": -1, "minimumDerived": 0},
        ])

    def test_cli_publishes_only_aggregate_counts(self):
        snap = clean_snapshot()
        member = snap["members"][0]
        member.update(optOut=True, status="PRIVATE_STATUS")
        snap["members"].append(dict(member, phone="+15025550001"))
        snap["events"][0]["activeEventSlug"] = "PRIVATE_EVENT"
        snap["jobs"] = [{"jobId": "PRIVATE_JOB", "status": "COMPLETE"}]
        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.object(pr, "load_snapshot", return_value=snap), \
                patch.dict(pr.os.environ, {"GITHUB_ACTIONS": "true"}), redirect_stdout(stdout):
            path = Path(directory) / "report.json"
            self.assertEqual(pr.main(["--json", str(path), "--fail-on-error"]), 2)
            raw = path.read_text()
        report = json.loads(raw)
        self.assertEqual(set(report), {"generatedAt", "readOnly", "tableCounts", "summary", "findingCounts"})
        self.assertEqual(sum(entry["count"] for entry in report["findingCounts"]), report["summary"]["findings"])
        counts = {entry["code"]: entry["count"] for entry in report["findingCounts"]}
        self.assertEqual(counts["MEMBER_CONSENT_CONFLICT"], 2)
        self.assertEqual(counts["MEMBER_POSSIBLE_DUPLICATE_IDENTITY"], 1)
        for secret in ("+15025551212", "...1212", "8bdea123", "40205", "identity:",
                       "Jordan", "Smith", "PRIVATE_STATUS", "PRIVATE_EVENT", "PRIVATE_JOB"):
            self.assertNotIn(secret, raw + stdout.getvalue())
        self.assertIn("[ERROR] MEMBER_CONSENT_CONFLICT: 2", stdout.getvalue())

    def test_cli_details_are_local_only(self):
        stdout = io.StringIO()
        snap = clean_snapshot()
        snap["members"][0]["optOut"] = True
        with patch.object(pr, "load_snapshot", return_value=snap) as load:
            with patch.dict(pr.os.environ, {"GITHUB_ACTIONS": "true"}), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    pr.main(["--details"])
                self.assertEqual(error.exception.code, 2)
                load.assert_not_called()
            with patch.dict(pr.os.environ, {"GITHUB_ACTIONS": "false"}), redirect_stdout(stdout):
                self.assertEqual(pr.main(["--details"]), 0)
        self.assertIn("phone:8bdea123:...1212", stdout.getvalue())

    def test_manual_github_workflow_is_read_only_and_does_not_block_by_default(self):
        workflow = (HERE.parents[1] / ".github" / "workflows" / "reconcile-production.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("python backend/tools/production_reconcile.py", workflow)
        self.assertRegex(workflow, r"uses: actions/upload-artifact@[0-9a-f]{40} # v7")
        self.assertIn("default: false", workflow)
        self.assertNotIn("terraform apply", workflow)

    def test_scan_all_paginates_and_never_calls_write_methods(self):
        table = MagicMock()
        table.scan.side_effect = [
            {"Items": [{"id": 1}], "LastEvaluatedKey": {"id": 1}},
            {"Items": [{"id": 2}]},
        ]
        self.assertEqual(pr._scan_all(table), [{"id": 1}, {"id": 2}])
        self.assertEqual(table.scan.call_count, 2)
        self.assertTrue(table.scan.call_args_list[0].kwargs["ConsistentRead"])
        table.put_item.assert_not_called()
        table.update_item.assert_not_called()
        table.delete_item.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
