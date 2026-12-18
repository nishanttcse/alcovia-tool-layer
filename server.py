import json
import os
import re
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SESSION_ORIGINAL = DATA / "sessions.original.json"
ACTIONS_LOG = ROOT / "actions_log.jsonl"
lock = threading.RLock()


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


ORIGINAL_SESSIONS = read_json(SESSION_ORIGINAL)


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def parse_datetime(value):
    if not isinstance(value, str):
        raise ValueError
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise


def load_state():
    return {
        "students": read_json(DATA / "students.json"),
        "parents": read_json(DATA / "parents.json"),
        "coaches": read_json(DATA / "coaches.json"),
        "roadmaps": read_json(DATA / "roadmaps.json"),
        "sessions": read_json(DATA / "sessions.json"),
        "progress": read_json(DATA / "progress_logs.json"),
        "faqs": read_json(DATA / "faqs.json"),
        "meta": read_json(DATA / "meta.json"),
    }


def response(ok, data=None, error=None):
    if ok:
        return {"ok": True, "data": data}
    return {"ok": False, "error": error}


def error(code, message):
    return {"code": code, "message": message}


def caller_is_valid(state, caller_id, role):
    if role == "teen":
        return any(s["student_id"] == caller_id for s in state["students"])
    if role == "parent":
        return any(p["parent_id"] == caller_id for p in state["parents"])
    if role == "coach":
        return any(c["coach_id"] == caller_id for c in state["coaches"])
    return False


def allowed_student_ids(state, caller_id, role):
    if role == "teen":
        return {caller_id} if any(s["student_id"] == caller_id for s in state["students"]) else set()
    if role == "parent":
        parent = next((p for p in state["parents"] if p["parent_id"] == caller_id), None)
        return set(parent["student_ids"]) if parent else set()
    if role == "coach":
        coach = next((c for c in state["coaches"] if c["coach_id"] == caller_id), None)
        return set(coach["student_ids"]) if coach else set()
    return set()


def student_authorized(state, caller_id, role, student_id):
    return student_id in allowed_student_ids(state, caller_id, role)


def public_session(session):
    summary = session.get("summary_for_family") or None
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary,
    }


TOOLS = [
    {
        "name": "list_students",
        "description": "List only the students the authenticated caller may act for. Optionally filter by case-insensitive name substring.",
        "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "additionalProperties": False},
    },
    {
        "name": "get_roadmap",
        "description": "Get a permitted student's goals and milestones. The student must be linked to the caller.",
        "input_schema": {"type": "object", "properties": {"student_id": {"type": "string"}}, "required": ["student_id"], "additionalProperties": False},
    },
    {
        "name": "list_sessions",
        "description": "List sessions for a permitted student. Use status upcoming or past; omit status to list both. Results are chronological.",
        "input_schema": {"type": "object", "properties": {"student_id": {"type": "string"}, "status": {"type": "string", "enum": ["upcoming", "past"]}}, "required": ["student_id"], "additionalProperties": False},
    },
    {
        "name": "get_progress",
        "description": "Get dated progress entries for a permitted student. from and to are inclusive ISO dates (YYYY-MM-DD).",
        "input_schema": {"type": "object", "properties": {"student_id": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}}, "required": ["student_id"], "additionalProperties": False},
    },
    {
        "name": "search_faqs",
        "description": "Search public FAQ questions and answers. Internal-only entries are returned only to authenticated coaches.",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
    },
    {
        "name": "reschedule_session",
        "description": "Reschedule a permitted student's scheduled session. The action requires at least 12 hours' notice and obeys the most recently updated rescheduling policy.",
        "input_schema": {"type": "object", "properties": {"session_id": {"type": "string"}, "new_datetime": {"type": "string"}}, "required": ["session_id", "new_datetime"], "additionalProperties": False},
    },
    {
        "name": "escalate_to_coach",
        "description": "Create an escalation task for a permitted student's assigned coach. Requires a reason and useful summary.",
        "input_schema": {"type": "object", "properties": {"student_id": {"type": "string"}, "reason": {"type": "string"}, "summary": {"type": "string"}}, "required": ["student_id", "reason", "summary"], "additionalProperties": False},
    },
    {
        "name": "log_feedback",
        "description": "Record feedback or a complaint for a permitted student. This is stored but sends no notification.",
        "input_schema": {"type": "object", "properties": {"student_id": {"type": "string"}, "text": {"type": "string"}}, "required": ["student_id", "text"], "additionalProperties": False},
    },
]


def append_action(record):
    with open(ACTIONS_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def next_action_id(prefix):
    if not ACTIONS_LOG.exists():
        return 1
    highest = 0
    prefix_pattern = r"^T-" if prefix == "T" else r"^FB-"
    with open(ACTIONS_LOG, "r", encoding="utf-8") as f:
        for line in f:
            try:
                record = json.loads(line)
                value = record.get("data", {}).get("id", "")
                match = re.match(prefix_pattern + r"(\d+)$", str(value))
                if match:
                    highest = max(highest, int(match.group(1)))
            except Exception:
                pass
    return highest + 1


def dispatch(tool, body):
    state = load_state()
    caller_id = body.get("caller_id")
    role = body.get("role")
    args = body.get("args")
    if not isinstance(caller_id, str) or not isinstance(role, str):
        return response(False, error=error("invalid_request", "caller_id and role are required"))
    if not isinstance(args, dict):
        return response(False, error=error("invalid_request", "args must be an object"))
    if not caller_is_valid(state, caller_id, role):
        return response(False, error=error("forbidden", "caller_id and role do not identify an authenticated caller"))

    if tool == "list_students":
        name = args.get("name")
        if name is not None and not isinstance(name, str):
            return response(False, error=error("invalid_request", "name must be a string"))
        allowed = allowed_student_ids(state, caller_id, role)
        students = []
        for s in state["students"]:
            if s["student_id"] not in allowed:
                continue
            if name is not None and name.strip().lower() not in s["name"].strip().lower():
                continue
            students.append({k: s[k] for k in ("student_id", "name", "grade", "coach_id", "status")})
        return response(True, {"students": students})

    required = {
        "get_roadmap": ["student_id"],
        "list_sessions": ["student_id"],
        "get_progress": ["student_id"],
        "search_faqs": ["query"],
        "reschedule_session": ["session_id", "new_datetime"],
        "escalate_to_coach": ["student_id", "reason", "summary"],
        "log_feedback": ["student_id", "text"],
    }.get(tool, [])
    missing = [key for key in required if key not in args or args[key] is None or args[key] == ""]
    if missing:
        return response(False, error=error("needs_clarification", "Missing required argument(s): " + ", ".join(missing)))

    if tool == "search_faqs":
        query = args["query"]
        if not isinstance(query, str):
            return response(False, error=error("invalid_request", "query must be a string"))
        tokens = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2]
        results = []
        for faq in state["faqs"]:
            if faq.get("audience") == "internal" and role != "coach":
                continue
            haystack = (faq["question"] + " " + faq["answer"]).lower()
            score = sum(1 for token in tokens if token in haystack)
            if score:
                results.append((score, faq))
        results.sort(key=lambda item: (-item[0], item[1]["updated_at"]), reverse=False)
        # Updated date is a tiebreaker in reverse chronology.
        results.sort(key=lambda item: item[1]["updated_at"], reverse=True)
        results.sort(key=lambda item: item[0], reverse=True)
        public = [{k: faq[k] for k in ("faq_id", "question", "answer", "updated_at")} for _, faq in results]
        return response(True, {"results": public})

    student_id = args.get("student_id")
    if tool in ("get_roadmap", "list_sessions", "get_progress", "escalate_to_coach", "log_feedback"):
        if not isinstance(student_id, str):
            return response(False, error=error("invalid_request", "student_id must be a string"))
        if not any(s["student_id"] == student_id for s in state["students"]):
            return response(False, error=error("not_found", "Student not found"))
        if not student_authorized(state, caller_id, role, student_id):
            return response(False, error=error("forbidden", "Caller is not permitted to act for this student"))

    if tool == "get_roadmap":
        roadmap = next((r for r in state["roadmaps"] if r["student_id"] == student_id), None)
        if not roadmap:
            return response(False, error=error("not_found", "Roadmap not found"))
        return response(True, roadmap)

    if tool == "list_sessions":
        status_filter = args.get("status")
        if status_filter is not None and status_filter not in ("upcoming", "past"):
            return response(False, error=error("invalid_request", "status must be upcoming, past, or omitted"))
        now = parse_datetime(state["meta"]["now"])
        sessions = []
        for session in state["sessions"]:
            if session["student_id"] != student_id:
                continue
            start = parse_datetime(session["start"])
            is_past = start < now or session["status"] in ("completed", "cancelled")
            bucket = "past" if is_past else "upcoming"
            if status_filter and bucket != status_filter:
                continue
            sessions.append((start, public_session(session)))
        sessions.sort(key=lambda item: item[0])
        return response(True, {"sessions": [item[1] for item in sessions]})

    if tool == "get_progress":
        from_date = args.get("from")
        to_date = args.get("to")
        for key, value in (("from", from_date), ("to", to_date)):
            if value is not None:
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except (TypeError, ValueError):
                    return response(False, error=error("invalid_request", f"{key} must be an ISO date (YYYY-MM-DD)"))
        if from_date and to_date and from_date > to_date:
            return response(False, error=error("invalid_request", "from must not be after to"))
        entries = []
        for entry in state["progress"]:
            if entry["student_id"] != student_id:
                continue
            if from_date and entry["date"] < from_date:
                continue
            if to_date and entry["date"] > to_date:
                continue
            entries.append({k: entry[k] for k in ("log_id", "student_id", "date", "text")})
        entries.sort(key=lambda entry: entry["date"])
        return response(True, {"entries": entries})

    if tool == "reschedule_session":
        session_id = args["session_id"]
        session = next((s for s in state["sessions"] if s["session_id"] == session_id), None)
        if not session:
            return response(False, error=error("not_found", "Session not found"))
        if not student_authorized(state, caller_id, role, session["student_id"]):
            return response(False, error=error("forbidden", "Caller is not permitted to reschedule this session"))
        if session["status"] != "scheduled":
            return response(False, error=error("invalid_request", "Only scheduled sessions can be rescheduled"))
        try:
            old = parse_datetime(session["start"])
            new = parse_datetime(args["new_datetime"])
            now = parse_datetime(state["meta"]["now"])
        except ValueError:
            return response(False, error=error("invalid_request", "new_datetime must be an ISO datetime"))
        if old.tzinfo is None or new.tzinfo is None:
            return response(False, error=error("invalid_request", "Datetimes must include a timezone offset"))
        if old <= now:
            return response(False, error=error("invalid_request", "Past sessions cannot be rescheduled"))
        if (old - now).total_seconds() < 12 * 3600:
            return response(False, error=error("invalid_request", "Sessions require at least 12 hours' notice"))
        if new <= now:
            return response(False, error=error("invalid_request", "New datetime must be in the future"))
        # Apply the most recently updated published policy: 3 reschedules per month.
        monthly = 0
        if ACTIONS_LOG.exists():
            for line in ACTIONS_LOG.read_text(encoding="utf-8").splitlines():
                try:
                    record = json.loads(line)
                    if record.get("tool") == "reschedule_session" and record.get("ok") and record.get("student_id") == session["student_id"]:
                        acted = parse_datetime(record["timestamp"])
                        if acted.year == now.year and acted.month == now.month:
                            monthly += 1
                except Exception:
                    pass
        if monthly >= 3:
            return response(False, error=error("invalid_request", "The three reschedules allowed this month have been used"))
        session["start"] = args["new_datetime"]
        write_json(DATA / "sessions.json", state["sessions"])
        append_action({"tool": "reschedule_session", "timestamp": state["meta"]["now"], "ok": True, "student_id": session["student_id"], "session_id": session_id, "data": {"id": session_id}})
        return response(True, {"session": public_session(session)})

    if tool == "escalate_to_coach":
        reason = args["reason"]
        summary = args["summary"]
        if not isinstance(reason, str) or not isinstance(summary, str) or not reason.strip() or not summary.strip():
            return response(False, error=error("invalid_request", "reason and summary must be non-empty strings"))
        student = next(s for s in state["students"] if s["student_id"] == student_id)
        number = next_action_id("T")
        task_id = f"T-{number:04d}"
        append_action({"tool": tool, "timestamp": state["meta"]["now"], "ok": True, "student_id": student_id, "data": {"id": task_id}})
        return response(True, {"task": {"task_id": task_id, "student_id": student_id, "coach_id": student["coach_id"], "reason": reason}})

    if tool == "log_feedback":
        text = args["text"]
        if not isinstance(text, str) or not text.strip():
            return response(False, error=error("invalid_request", "text must be a non-empty string"))
        number = next_action_id("FB")
        feedback_id = f"FB-{number:04d}"
        append_action({"tool": tool, "timestamp": state["meta"]["now"], "ok": True, "student_id": student_id, "data": {"id": feedback_id}})
        return response(True, {"feedback": {"feedback_id": feedback_id, "student_id": student_id}})

    return response(False, error=error("invalid_request", "Unknown tool"))


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if urlparse(self.path).path == "/tools":
            self.send_json(200, {"tools": TOOLS})
            return
        self.send_json(404, response(False, error=error("not_found", "Endpoint not found")))

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/reset":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                with lock:
                    write_json(DATA / "sessions.json", ORIGINAL_SESSIONS)
                    if ACTIONS_LOG.exists():
                        ACTIONS_LOG.unlink()
                # Preserve pristine reset by reload of original repository copy.
                self.send_json(200, {"ok": True, "data": {"reset": True}})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": {"code": "invalid_request", "message": str(exc)}})
            return
        match = re.fullmatch(r"/tools/([A-Za-z_]+)", path)
        if not match:
            self.send_json(404, response(False, error=error("not_found", "Endpoint not found")))
            return
        tool = match.group(1)
        if tool not in {t["name"] for t in TOOLS}:
            self.send_json(404, response(False, error=error("not_found", "Tool not found")))
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            self.send_json(400, response(False, error=error("invalid_request", "Request body must be a JSON object")))
            return
        with lock:
            payload = dispatch(tool, body)
        self.send_json(200 if payload["ok"] else 400, payload)

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Alcovia tools listening on http://0.0.0.0:{port}", flush=True)
    server.serve_forever()
