import os
import unittest

import server


class ToolTests(unittest.TestCase):
    def setUp(self):
        server.write_json(server.DATA / "sessions.json", server.ORIGINAL_SESSIONS)
        if server.ACTIONS_LOG.exists():
            server.ACTIONS_LOG.unlink()

    def tearDown(self):
        server.write_json(server.DATA / "sessions.json", server.ORIGINAL_SESSIONS)
        if server.ACTIONS_LOG.exists():
            server.ACTIONS_LOG.unlink()

    def call(self, tool, caller_id, role, args):
        return server.dispatch(tool, {"caller_id": caller_id, "role": role, "args": args})

    def test_parent_lists_only_linked_students(self):
        result = self.call("list_students", "P004", "parent", {})
        self.assertTrue(result["ok"])
        self.assertEqual(
            {"ST005", "ST006"},
            {student["student_id"] for student in result["data"]["students"]},
        )

    def test_cross_student_access_is_forbidden(self):
        result = self.call("get_roadmap", "P001", "parent", {"student_id": "ST002"})
        self.assertFalse(result["ok"])
        self.assertEqual("forbidden", result["error"]["code"])

    def test_teen_does_not_receive_internal_faq(self):
        result = self.call("search_faqs", "ST004", "teen", {"query": "founder's sign-off"})
        self.assertTrue(result["ok"])
        self.assertFalse(any(faq["faq_id"] == "F020" for faq in result["data"]["results"]))
        coach = self.call("search_faqs", "C03", "coach", {"query": "founder's sign-off"})
        self.assertEqual("F020", coach["data"]["results"][0]["faq_id"])

    def test_reschedule_updates_later_reads(self):
        result = self.call(
            "reschedule_session",
            "P014",
            "parent",
            {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        )
        self.assertTrue(result["ok"])
        listed = self.call("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
        rescheduled = next(
            session for session in listed["data"]["sessions"]
            if session["session_id"] == "S005"
        )
        self.assertEqual("2026-12-28T17:30:00+05:30", rescheduled["start"])

    def test_reschedule_requires_notice(self):
        result = self.call(
            "reschedule_session",
            "P008",
            "parent",
            {"session_id": "S007", "new_datetime": "2026-12-22T19:00:00+05:30"},
        )
        self.assertFalse(result["ok"])

    def test_actions_require_non_empty_fields(self):
        escalation = self.call(
            "escalate_to_coach",
            "P009",
            "parent",
            {"student_id": "ST009", "reason": "", "summary": "details"},
        )
        self.assertEqual("needs_clarification", escalation["error"]["code"])


if __name__ == "__main__":
    unittest.main()
