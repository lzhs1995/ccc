"""Keep a new b check's retry text only while its original task is provable.

The origin is a lookup hint, never input authorization. Native identity,
current failed turn, the complete check history and our durable sends must
agree. An unresolved b check must never silently become an ordinary continuation.
"""
from collections import OrderedDict
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid

from ccc_codex_queue import epoch

POLICY = "fixed-check-v1"
HISTORY_BYTES = 8 * 1024 * 1024


def _generation(path):
    value = path.stat()
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _read(path, limit):
    before = _generation(path)
    if before[2] > limit:
        raise ValueError("private check evidence exceeds read limit")
    data = path.read_bytes()
    if len(data) != before[2] or _generation(path) != before:
        raise ValueError("private check evidence changed while reading")
    return data, before


def _read_session_window(path, limit):
    """Read the session header and a bounded, line-aligned transcript suffix."""
    before = _generation(path)
    windowed = False
    if before[2] <= limit:
        data = path.read_bytes()
    else:
        windowed = True
        with path.open("rb") as handle:
            header = handle.readline(16385)
            if len(header) > 16384 or not header.endswith(b"\n"):
                raise ValueError("private check session header exceeds limit")
            start = max(len(header), before[2] - limit)
            # A suffix starting just after a newline already has a complete record.
            handle.seek(start - 1)
            aligned = handle.read(1) == bytes([10])
            tail = handle.read(limit)
            if not aligned:
                tail = tail.partition(bytes([10]))[2]
        if not tail.endswith(b"\n"):
            raise ValueError("private check transcript has an incomplete tail")
        data = header + tail
    if not data.endswith(b"\n") or _generation(path) != before:
        raise ValueError("private check evidence changed while reading")
    return data, before, windowed


def _json(path, limit=1024 * 1024, *, generations=None):
    data, generation = _read(path, limit)
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("private check evidence is not an object")
    if generations is not None:
        generations[path] = generation
    return value


def _unchanged(generations):
    for path, expected in generations.items():
        try:
            actual = _generation(path)
        except FileNotFoundError:
            actual = None
        if actual != expected:
            return False
    return True


def _directory(config_path, surface_id):
    uuid.UUID(surface_id)
    return Path(config_path).parent / "private-checks" / surface_id


def _identity(config_path, job, slot):
    from ccc_workspace_batch import EMPTY_CWD_POLICY, PROMPT, startup_mode
    confirmation = slot.get("confirmation", {})
    if (job.get("check_retry_policy") != POLICY or job.get("cwd_policy") != EMPTY_CWD_POLICY
            or job.get("initial_prompt") != PROMPT or startup_mode(job, config_path) != "private_check"
            or any(str(key).startswith("access_") for key in job)
            or any(str(key).startswith("access_") for key in slot)
            or slot.get("phase") != "confirmed" or confirmation.get("confirmed") is not True
            or confirmation.get("started") is not True or confirmation.get("prompt") is not True
            or confirmation.get("blocked")
            or not confirmation.get("task_id") or not confirmation.get("task_at")
            or not slot.get("launch_id") or not slot.get("transcript")
            or type(slot.get("pid")) is not int or slot["pid"] <= 0
            or type(slot.get("process_start")) not in {int, float} or slot["process_start"] <= 0
            or not slot["process_start"] < float("inf")
            or type(slot.get("index")) is not int or not 0 <= slot["index"] < 50
            or not isinstance(confirmation.get("identity"), list) or len(confirmation["identity"]) != 2
            or confirmation.get("session_id") != slot.get("session_id")):
        return None
    for value in (job["id"], job["workspace_id"], slot["surface_id"], slot["session_id"], slot["launch_id"]):
        uuid.UUID(value)
    return {"version": 1, "job_id": job["id"], "workspace_id": job["workspace_id"],
            "surface_id": slot["surface_id"], "index": slot["index"], "launch_id": slot["launch_id"],
            "session_id": slot["session_id"], "pid": slot["pid"], "process_start": slot["process_start"],
            "transcript": str(Path(slot["transcript"]).resolve()), "identity": confirmation["identity"],
            "first_turn_id": confirmation["task_id"], "first_turn_at": epoch(confirmation["task_at"])}


def record_origin(config_path, job, slot):
    """An optional immutable lookup, published only after first-task proof.

    Failure to publish cannot withhold a proven startup hold. Old b sessions
    without an explicit policy keep their original continuation behavior.
    """
    try:
        origin = _identity(config_path, job, slot)
        if origin is None:
            return False
        from cmux_codex_watch import ensure_app_dir
        directory = _directory(config_path, slot["surface_id"])
        ensure_app_dir(directory)
        path = directory / "origin.json"
        data = (json.dumps(origin, sort_keys=True) + "\n").encode()
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return _json(path, 16384) == origin
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return False


def _turns(data, session_id, message):
    """Fail closed on other input/output, an incomplete turn or an aborted task."""
    from ccc_workspace_batch import _startup_context
    if not data.endswith(b"\n"):
        return None
    lines = data.splitlines()
    meta = json.loads(lines[0])
    if meta.get("type") != "session_meta" or meta.get("payload", {}).get("id") != session_id:
        return None
    turns, current, pending = [], None, {}
    for line in lines[1:]:
        event = json.loads(line)
        if not isinstance(event, dict) or not isinstance(event.get("payload"), dict):
            return None
        payload = event["payload"]
        kind = payload.get("type") if event.get("type") == "event_msg" else ""
        if event.get("type") == "session_meta" or kind in {"turn_aborted", "task_aborted"} or kind.startswith("goal_"):
            return None
        if event.get("type") == "response_item":
            if payload.get("role") == "assistant" or payload.get("type") in {
                "function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output",
            }:
                return None
            if payload.get("role") == "user":
                content = payload.get("content")
                if not isinstance(content, list) or not content or any(
                        not isinstance(p, dict) or p.get("type") != "input_text"
                        or not isinstance(p.get("text"), str) for p in content):
                    return None
                text = "\n".join(p["text"] for p in content)
                if _startup_context(text):
                    continue
                if text != message:
                    return None
                destination = current if current is not None else pending
                destination["response_count"] = destination.get("response_count", 0) + 1
                if destination["response_count"] > 1:
                    return None
        if kind == "task_started":
            if current is not None or not payload.get("turn_id") or len(turns) >= 2048:
                return None
            current = {**pending, "id": payload["turn_id"], "started_at": epoch(event["timestamp"])}
            pending = {}
        elif kind == "user_message":
            if (payload.get("message") != message
                    or any(payload.get(key) for key in ("images", "local_images", "text_elements"))):
                return None
            destination = current if current is not None else pending
            destination["user_count"] = destination.get("user_count", 0) + 1
            if destination["user_count"] > 1:
                return None
        elif kind == "item_completed":
            item = payload.get("item", {})
            content = item.get("content") if isinstance(item, dict) else None
            if (current is None or payload.get("turn_id") != current["id"]
                    or item.get("type") != "UserMessage" or not isinstance(content, list) or not content
                    or any(not isinstance(p, dict) or p.get("type") != "text"
                           or not isinstance(p.get("text"), str) or p.get("text_elements") for p in content)
                    or "\n".join(p["text"] for p in content) != message):
                return None
            current["item_count"] = current.get("item_count", 0) + 1
            if current["item_count"] > 1:
                return None
        elif kind in {"agent_message", "agent_reasoning"} and any(
                payload.get(key) for key in ("message", "text")):
            return None
        elif kind == "task_complete":
            if (current is None or payload.get("turn_id") != current["id"]
                    or not any(current.get(key) == 1 for key in ("user_count", "response_count", "item_count"))
                    or not isinstance(payload.get("error"), dict) or not payload["error"]
                    or payload.get("last_agent_message")):
                return None
            current["at"] = epoch(event["timestamp"])
            if current["at"] < current["started_at"]:
                return None
            turns.append(current)
            current = None
    if current is not None or pending or not turns or len({t["id"] for t in turns}) != len(turns):
        return None
    return turns


def _completed_check(data, origin, message):
    """Read an original check's native OK, including ordinary followups after failure."""
    from ccc_workspace_batch import _startup_context
    from cmux_codex_watch import CONTINUE_ECHO_PHRASES
    if not data.endswith(b"\n"):
        return None
    lines = data.splitlines()
    meta = json.loads(lines[0])
    if meta.get("type") != "session_meta" or meta.get("payload", {}).get("id") != origin["session_id"]:
        return None
    current, pending, turns, seen = None, {}, [], set()

    # Keep the legacy explicit-final format independent. Only the phase-free
    # fallback needs a closed set of native events across the short check.
    simple_history = True

    def record_input(text, channel, turn_id):
        turn = current if current is not None else pending
        if turn_id is not None:
            if turn.get("turn_id", turn_id) != turn_id:
                return False
            turn["turn_id"] = turn_id
        if text != message and (not turns or turns[-1]["ok"] or text not in CONTINUE_ECHO_PHRASES):
            return False
        # Multiple native representations must describe the same single input.
        if channel in turn or turn.get("input", text) != text:
            return False
        turn[channel] = True
        turn["input"] = text
        return True

    for line in lines[1:]:
        event = json.loads(line)
        payload = event.get("payload")
        if not isinstance(payload, dict):
            return None
        kind = payload.get("type", "") if event.get("type") == "event_msg" else ""
        if event.get("type") == "event_msg":
            simple_history &= kind in {"task_started", "task_complete", "user_message", "item_completed",
                                      "thread_settings_applied", "token_count"}
        elif event.get("type") == "response_item":
            simple_history &= (payload.get("type") == "reasoning" or (payload.get("type") == "message"
                               and payload.get("role") in ("user", "assistant", "developer", "system")))
        else:
            simple_history &= event.get("type") in ("world_state", "turn_context", "token_usage_record")
        if current is not None and "unphased_id" in current:
            # After the item, allow only its one mirror, usage and completion.
            if not (kind in {"token_count", "task_complete"} or event.get("type") == "token_usage_record"
                    or (event.get("type") == "response_item" and payload.get("role") == "assistant")):
                return None
        if event.get("type") == "session_meta" or kind in {"turn_aborted", "task_aborted"} or kind.startswith("goal_"):
            return None
        if any(key in payload and payload[key] != origin["session_id"] for key in ("thread_id", "session_id")):
            return None
        if current is not None and "turn_id" in payload and payload["turn_id"] != current["turn_id"]:
            return None
        if event.get("type") == "response_item":
            item_type, role = payload.get("type"), payload.get("role")
            if item_type in {"function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"}:
                return None
            if role in {"user", "assistant"}:
                content = payload.get("content")
                expected = "input_text" if role == "user" else "output_text"
                if not isinstance(content, list) or not content or any(
                        not isinstance(p, dict) or p.get("type") != expected
                        or not isinstance(p.get("text"), str) for p in content):
                    return None
                text = "\n".join(p["text"] for p in content)
                if role == "user":
                    if _startup_context(text):
                        continue
                    if not record_input(text, "response_input", payload.get("turn_id")):
                        return None
                elif current is None or text.strip() != "OK" or payload.get("channel") not in (None, "final"):
                    return None
                elif "unphased_id" in current:
                    # The native CLI can omit phase. Require its completed mirror
                    # for this exact message and turn before counting the final OK.
                    meta = payload.get("internal_chat_message_metadata_passthrough")
                    if (current.get("assistant_seen") or item_type != "message"
                            or payload.get("id") != current["unphased_id"]
                            or payload.get("status") != "completed" or payload.get("error")
                            or payload.get("phase", "final_answer") != "final_answer"
                            or not isinstance(meta, dict) or meta.get("turn_id") != current["turn_id"]
                            or any(meta.get(k, origin["session_id"]) != origin["session_id"]
                                   for k in ("thread_id", "session_id"))
                            or len(content) != 1 or text != "OK"):
                        return None
                if role == "assistant":
                    current["assistant_seen"] = True
        if kind == "task_started":
            turn_id = payload.get("turn_id")
            if (current is not None or not turn_id or turn_id in seen or len(turns) >= 2048
                    or pending.get("turn_id", turn_id) != turn_id):
                return None
            seen.add(turn_id)
            current = {**pending, "turn_id": turn_id, "started_at": epoch(event["timestamp"])}
            if turns and (turns[-1]["ok"] or current["started_at"] < turns[-1]["at"]):
                return None
            pending = {}
        elif kind == "user_message":
            if (any(payload.get(key) for key in ("images", "local_images", "text_elements"))
                    or not record_input(payload.get("message"), "user_event", payload.get("turn_id"))):
                return None
        elif kind == "item_completed":
            item = payload.get("item", {})
            content = item.get("content") if isinstance(item, dict) else None
            if (current is None or payload.get("turn_id") != current["turn_id"]
                    or payload.get("thread_id", origin["session_id"]) != origin["session_id"]):
                return None
            if isinstance(item, dict) and item.get("type") == "Reasoning":
                continue
            if isinstance(item, dict) and item.get("type") == "AgentMessage":
                if (item.get("phase", "final_answer") != "final_answer" or not isinstance(content, list)
                        or len(content) != 1 or not isinstance(content[0], dict)
                        or content[0].get("type") != "Text" or content[0].get("text") != "OK"
                        or "unphased_id" in current):
                    return None
                if "phase" not in item:
                    if (not simple_history or "input" not in current
                            or current.get("agent_seen") or current.get("assistant_seen")
                            or item.get("turn_id", current["turn_id"]) != current["turn_id"]
                            or any(item.get(k, origin["session_id"]) != origin["session_id"]
                                   for k in ("thread_id", "session_id"))
                            or not isinstance(item.get("id"), str) or not item["id"].strip()
                            or payload.get("thread_id") != origin["session_id"]
                            or item.get("channel") not in (None, "final")):
                        return None
                    current["unphased_id"] = item["id"]
                current["agent_seen"] = True
                continue
            if (not isinstance(item, dict)
                    or item.get("type") != "UserMessage" or not isinstance(content, list) or not content
                    or any(not isinstance(p, dict) or p.get("type") != "text"
                           or not isinstance(p.get("text"), str) or p.get("text_elements") for p in content)
                    or not record_input("\n".join(p["text"] for p in content), "item_input", payload["turn_id"])):
                return None
        elif kind == "agent_message" and payload.get("message"):
            if current is None or str(payload["message"]).strip() != "OK":
                return None
        elif kind == "task_complete":
            if (current is None or payload.get("turn_id") != current["turn_id"]
                    or "input" not in current):
                return None
            at = epoch(event["timestamp"])
            if at < current["started_at"]:
                return None
            ok = not payload.get("error") and payload.get("last_agent_message", "").strip() == "OK"
            if "unphased_id" in current and (not current.get("assistant_seen") or not ok):
                return None
            if not ok and (not isinstance(payload.get("error"), dict) or not payload["error"]
                           or payload.get("last_agent_message")):
                return None
            turns.append({**current, "at": at, "ok": ok})
            current = None
    if (current is not None or pending or not turns or not turns[-1]["ok"]
            or any(turn["ok"] for turn in turns[:-1])
            or (turns[0]["turn_id"], turns[0]["started_at"]) != (origin["first_turn_id"], origin["first_turn_at"])):
        return None
    if "unphased_id" in turns[-1] and not simple_history:
        return None
    return {"turn_id": turns[-1]["turn_id"], "completed_at": turns[-1]["at"], "message": "OK",
            "completion_kind": "ordinary_continue" if any(t["input"] != message for t in turns) else "short_check"}


def _separate_user_task(data, turn, message, first_turn_id, first_turn_at, *, windowed=False):
    """Prove a native user task after the original check and its failed turn."""
    from ccc_workspace_batch import _startup_context
    from cmux_codex_watch import CONTINUE_ECHO_PHRASES
    if (turn.get("kind") != "task_complete" or not turn.get("turn_id")
            or not isinstance(turn.get("error"), dict) or not turn["error"] or not data.endswith(b"\n")):
        return False
    rows = data.splitlines()
    meta = json.loads(rows[0])
    if meta.get("type") != "session_meta" or meta["payload"].get("id") != turn["session_id"]:
        return False
    final = json.loads(rows[-1])
    end = final["payload"]
    if (final.get("type") != "event_msg" or end.get("type") != "task_complete"
            or end.get("turn_id") != turn["turn_id"] or end.get("error") != turn["error"]
            or epoch(final["timestamp"]) != turn.get("at")):
        return False
    if any(k in end and end[k] != turn["session_id"] for k in ("session_id", "thread_id")):
        return False
    turns, current, seen = [], None, set()
    windowed_origin_input = False
    blocked_flags = ("isMeta", "isSynthetic", "isSidechain", "isCompactSummary")

    def add_input(text, channel, payload):
        if any(payload.get(key) is True for key in blocked_flags):
            return False
        if any(key in payload and payload[key] != turn["session_id"]
               for key in ("session_id", "thread_id")):
            return False
        if payload.get("turn_id", current["id"]) != current["id"]:
            return False
        if not isinstance(text, str):
            return False
        if _startup_context(text):
            return True
        text = text.strip()
        if not text or channel in current["channels"]:
            return False
        if current["input"] is not None and current["input"] != text:
            return False
        current["input"] = text
        current["channels"].add(channel)
        return True

    for raw in rows[1:]:
        row = json.loads(raw)
        if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
            return False
        item = row["payload"]
        if any(key in item and item[key] != turn["session_id"]
               for key in ("session_id", "thread_id")):
            return False
        kind = item.get("type") if row.get("type") == "event_msg" else None
        if kind in {"turn_aborted", "task_aborted"}:
            return False
        if kind == "task_started":
            started_at = epoch(row["timestamp"])
            if (current is not None or not item.get("turn_id")
                    or item["turn_id"] in seen
                    or turns and started_at < turns[-1]["at"]):
                return False
            seen.add(item["turn_id"])
            current = {"id": item["turn_id"], "started_at": epoch(row["timestamp"]),
                       "input": None, "channels": set()}
            continue
        if kind == "task_complete":
            if current is None:
                at = epoch(row["timestamp"])
                if (windowed and item.get("turn_id") == first_turn_id
                        and at >= first_turn_at and windowed_origin_input
                        and isinstance(item.get("error"), dict)
                        and item["error"]):
                    continue
                return False
            if item.get("turn_id") != current["id"] or current["input"] is None:
                return False
            at = epoch(row["timestamp"])
            if at < current["started_at"]:
                return False
            turns.append({**current, "at": at, "error": item.get("error")})
            current = None
            continue
        if row.get("type") == "event_msg" and kind == "user_message":
            if current is None:
                if (not windowed or windowed_origin_input
                        or item.get("message") != message
                        or item.get("turn_id") not in (None, first_turn_id)
                        or epoch(row["timestamp"]) < first_turn_at):
                    return False
                windowed_origin_input = True
            elif not add_input(item.get("message"), "user_event", item):
                return False
        elif row.get("type") == "event_msg" and kind == "item_completed":
            value = item.get("item")
            if isinstance(value, dict) and value.get("type") == "UserMessage":
                content = value.get("content")
                if (current is None or not isinstance(content, list) or not content
                        or any(not isinstance(part, dict) or part.get("type") != "text"
                               or not isinstance(part.get("text"), str)
                               or part.get("text_elements") for part in content)
                        or not add_input("\n".join(part["text"] for part in content),
                                         "item_completed", item)):
                    return False
        elif row.get("type") == "response_item" and item.get("role") == "user":
            content = item.get("content")
            metadata = item.get("internal_chat_message_metadata_passthrough")
            if (current is None or not isinstance(content, list) or not content
                    or any(not isinstance(part, dict) or part.get("type") != "input_text"
                           or not isinstance(part.get("text"), str) for part in content)):
                return False
            if metadata is not None and (not isinstance(metadata, dict)
                    or metadata.get("turn_id") != current["id"]
                    or metadata.get("content_item_kinds") != ["user.text"]):
                return False
            if not add_input("\n".join(part["text"] for part in content),
                             "response_item", item):
                return False
    if current is not None or not turns or turns[-1]["id"] != turn["turn_id"]:
        return False
    latest = turns[-1]
    if (latest["error"] != turn["error"] or latest["at"] != turn.get("at")
            or not latest["error"]):
        return False
    first = next((index for index, value in enumerate(turns)
                  if value["id"] == first_turn_id), None)
    if first is None:
        if not windowed:
            return False
        if not turns or any(value["started_at"] <= first_turn_at for value in turns):
            return False
        following = turns
    else:
        if turns[first]["input"] != message or not turns[first]["error"]:
            return False
        following = turns[first + 1:]
    separate = False
    for value in following:
        if not value["error"]:
            return False
        text = value["input"]
        if text == message:
            separate = False
        elif text not in {message, *CONTINUE_ECHO_PHRASES}:
            separate = True
    return separate


class PrivateChecks:
    def __init__(self, config_path, sessions_root):
        self.config_path, self.sessions_root = Path(config_path), Path(sessions_root).resolve()
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.documents = OrderedDict()
        self.document_bytes = 0
        self.completions = OrderedDict()
        self.lock = threading.Lock()

    def _document(self, path, limit, generations):
        # Cache parsed bytes, never permission. Every use checks the complete
        # file generation, and select rechecks all generations after the sends
        # ledger read. Fifty slots can share a job parse without sharing their
        # native identity, turn proof or mutable sends ledger.
        before = _generation(path)
        if before[2] > limit:
            raise ValueError("private check evidence exceeds read limit")
        with self.lock:
            cached = self.documents.get(path)
            if cached and cached[0] == before:
                self.documents.move_to_end(path)
                generations[path] = before
                return cached[1]
        data, signature = _read(path, limit)
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError("private check evidence is not an object")
        with self.lock:
            old = self.documents.pop(path, None)
            if old:
                self.document_bytes -= old[0][2]
            self.documents[path] = (signature, value)
            self.document_bytes += signature[2]
            while len(self.documents) > 4096 or self.document_bytes > 32 * 1024 * 1024:
                _, removed = self.documents.popitem(last=False)
                self.document_bytes -= removed[0][2]
        generations[path] = signature
        return value

    def _ledger_path(self, target):
        return _directory(self.config_path, target["surface_id"]) / "sends.json"

    def _ledger(self, target, *, generations=None):
        path = self._ledger_path(target)
        try:
            value = _json(path, generations=generations)
        except FileNotFoundError:
            if generations is not None:
                generations[path] = None
            return {}
        except (ValueError, TypeError) as exc:
            raise RuntimeError("private check sends unavailable") from exc
        if not all(isinstance(v, dict) for v in value.values()):
            raise ValueError("invalid private check sends")
        return value

    def _history(self, path, session_id, message):
        before = _generation(path)
        with self.lock:
            cached = self.cache.pop(path, None)
            if cached and cached[0] == before and cached[1] == session_id:
                self.cache[path] = cached
                return cached[2], before
            if cached:
                self.cache_bytes -= cached[0][2]
        data, signature = _read(path, HISTORY_BYTES)
        turns = _turns(data, session_id, message)
        with self.lock:
            previous = self.cache.pop(path, None)
            if previous:
                self.cache_bytes -= previous[0][2]
            self.cache[path] = (signature, session_id, turns)
            self.cache_bytes += signature[2]
            while len(self.cache) > 2048 or self.cache_bytes > 32 * 1024 * 1024:
                _, removed = self.cache.popitem(last=False)
                self.cache_bytes -= removed[0][2]
        return turns, signature

    def completed(self, target, session_id):
        """Read-only UI evidence bound to a confirmed batch slot and session."""
        try:
            generations = {}
            directory = _directory(self.config_path, target["surface_id"])
            origin = self._document(directory / "origin.json", 16384, generations)
            if any(origin.get(key) != target.get(key) for key in ("workspace_id", "surface_id")) or origin.get("session_id") != session_id:
                return None
            from ccc_workspace_batch import job_path, PROMPT
            job = self._document(job_path(self.config_path, origin["job_id"]), 2 * 1024 * 1024, generations)
            slots = [slot for slot in job.get("slots", []) if slot.get("surface_id") == target["surface_id"]]
            if len(slots) != 1 or _identity(self.config_path, job, slots[0]) != origin:
                return None
            receipt = self._document(job_path(self.config_path, origin["job_id"]).parent / f"surface-{origin['index']}.json", 16384, generations)
            if any(receipt.get(key) != origin[key] for key in ("workspace_id", "surface_id", "launch_id")):
                return None
            path = Path(origin["transcript"])
            if path.resolve() != path or not path.is_relative_to(self.sessions_root):
                return None
            signature = _generation(path)
            if origin["identity"] != list(signature[:2]) or signature[2] > HISTORY_BYTES:
                return None
            # HFS+ can report identical metadata for same-size in-place edits.
            whole_seconds = all(ns % 1_000_000_000 == 0 for ns in signature[3:])
            with self.lock:
                cached = self.completions.get(path)
            if not whole_seconds and cached and cached[:2] == (signature, origin):
                completed = cached[2]
            else:
                data, observed = _read(path, HISTORY_BYTES)
                if observed != signature:
                    return None
                completed = _completed_check(data, origin, PROMPT)
                if whole_seconds:
                    if completed and _read(path, HISTORY_BYTES) != (data, signature):
                        return None
                else:
                    with self.lock:
                        self.completions[path] = (signature, origin, completed)
                        self.completions.move_to_end(path)
                        while len(self.completions) > 2048:
                            self.completions.popitem(last=False)
            generations[path] = signature
            if completed and _unchanged(generations):
                return {"origin": origin, **completed, "transcript_generation": list(signature)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, IndexError):
            pass
        return None

    def hold_ordinary(self, target, read_turn, rules):
        """Veto a fallback to the ordinary prompt on an unresolved short check.

        This method cannot select a message or authorize a send. A known slot
        with a missing receipt, torn ledger or changing proof waits for a new
        observation. A distinct native user task leaves the short check.
        """
        from ccc_workspace_batch import job_path, PROMPT
        try:
            directory = _directory(self.config_path, target["surface_id"])
        except (ValueError, AttributeError, TypeError, KeyError):
            return False
        versions = {}
        try:
            try:
                origin = self._document(directory / "origin.json", 16384, versions)
            except FileNotFoundError:
                # A confirmed slot can precede publication of its origin.
                # Limit fallback lookup to this workspace's registered jobs.
                versions[directory / "origin.json"] = None
                origin = None
            if origin is not None and (origin.get("workspace_id") != target["workspace_id"]
                                        or origin.get("surface_id") != target["surface_id"]):
                return True
            ids = ([origin["job_id"]] if origin is not None else list(dict.fromkeys(
                r[k] for r in rules if r.get("workspace_id") == target["workspace_id"]
                for k in ("active_batch_id", "last_batch_id") if r.get(k))))
            if not ids:
                return False
            turn = read_turn()
            if (origin and isinstance(turn, dict) and turn.get("session_id") and origin.get("session_id")
                    and turn["session_id"] != origin["session_id"]):
                return not _unchanged(versions)
            for job_id in ids:
                try:
                    job = self._document(job_path(self.config_path, job_id), 2 * 1024 * 1024, versions)
                except FileNotFoundError:
                    if origin is not None:
                        return True
                    continue
                if "native_access_policy" in job or any(str(k).startswith("access_") for k in job):
                    continue
                if job.get("check_retry_policy") != POLICY:
                    if origin is not None:
                        return True
                    continue
                slots = [s for s in job["slots"] if s.get("surface_id") == target["surface_id"]]
                if not slots and origin is None:
                    continue
                if len(slots) != 1 or job.get("workspace_id") != target["workspace_id"]:
                    return True
                identity = _identity(self.config_path, job, slots[0])
                if not identity or (origin is not None and identity != origin):
                    return True
                if not isinstance(turn, dict) or not turn.get("session_id"):
                    return True
                if turn["session_id"] != identity["session_id"]:
                    continue
                if turn.get("turn_id") == identity["first_turn_id"]:
                    return True
                path = Path(identity["transcript"])
                if path.resolve() != path or not path.is_relative_to(self.sessions_root):
                    return True
                data, signature, windowed = _read_session_window(path, HISTORY_BYTES)
                versions[path] = signature
                if (identity["identity"] != list(signature[:2])
                        or turn.get("signature") != list(signature[1:4])
                        or not _separate_user_task(data, turn, PROMPT, identity["first_turn_id"],
                                                   identity["first_turn_at"], windowed=windowed)):
                    return True
            return not _unchanged(versions)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, IndexError):
            return True

    def select(self, target, read_turn, *, snapshot=None):
        """Return one immutable message proof. Check hold_ordinary before falling back."""
        try:
            generations = {}
            directory = _directory(self.config_path, target["surface_id"])
            origin = self._document(directory / "origin.json", 16384, generations)
            if (origin.get("workspace_id") != target["workspace_id"]
                    or origin.get("surface_id") != target["surface_id"]):
                return None
            from ccc_workspace_batch import job_path, PROMPT
            path = job_path(self.config_path, origin["job_id"])
            job = self._document(path, 2 * 1024 * 1024, generations)
            slots = [s for s in job.get("slots", []) if s.get("surface_id") == target["surface_id"]]
            if len(slots) != 1 or _identity(self.config_path, job, slots[0]) != origin:
                return None
            descriptor = path.parent / "access.json"
            if descriptor.exists():
                return None
            generations[descriptor] = None
            receipt = self._document(path.parent / f"surface-{origin['index']}.json", 16384, generations)
            if any(receipt.get(key) != origin[key] for key in ("workspace_id", "surface_id", "launch_id")):
                return None
            turn = read_turn()
            if (not isinstance(turn, dict) or turn.get("kind") != "task_complete"
                    or not isinstance(turn.get("error"), dict) or not turn["error"]
                    or any(turn.get(key) != origin[key] for key in ("pid", "process_start", "session_id"))):
                return None
            path = Path(origin["transcript"])
            if path.resolve() != path or not path.is_relative_to(self.sessions_root):
                return None
            turns, generation = self._history(path, origin["session_id"], PROMPT)
            if (not turns or origin["identity"] != list(generation[:2])
                    or turn.get("signature") != [generation[1], generation[2], generation[3]]
                    or _generation(path) != generation
                    or (turns[0]["id"], turns[0]["started_at"]) != (origin["first_turn_id"], origin["first_turn_at"])
                    or (turns[-1]["id"], turns[-1]["at"]) != (turn.get("turn_id"), turn.get("at"))):
                return None
            generations[path] = generation
            sends = self._ledger(target, generations=generations)
            # Index this freshly read ledger only; never cache authorization.
            # Preserve all attempts for a turn so duplicates still veto input.
            sends_by_turn = {}
            for record in sends.values():
                failed_id = record.get("failed_turn_id")
                if isinstance(failed_id, str):
                    sends_by_turn.setdefault(failed_id, []).append(record)
            # A late, complete native successor with this exact batch prompt
            # permits its NEW failed turn to be considered. It neither attributes
            # that message to an uncertain sender nor settles/replays the old
            # attempt: the original intent/unknown receipt remains unchanged.
            for previous, following in zip(turns, turns[1:]):
                matched = [r for r in sends_by_turn.get(previous["id"], ()) if r.get("origin") == origin
                           and r.get("failed_turn_id") == previous["id"] and r.get("failed_at") == previous["at"]
                           and r.get("message") == PROMPT
                           and ((r.get("phase") == "accepted"
                                 and type(r.get("io_started_at")) in {int, float}
                                 and previous["at"] <= r["io_started_at"] <= following["started_at"] + .001)
                                or (r.get("phase") in {"intent", "unknown"}
                                    and type(r.get("io_intent_at")) in {int, float}
                                    and previous["at"] <= r["io_intent_at"] <= following["started_at"] + .001))]
                if len(matched) != 1:
                    return None
            # The sends ledger can block on I/O after the history was read.
            # A user message/goal may already be logged before task_started;
            # every source, including absence of an N descriptor, must still
            # describe the same snapshot when this proof is returned.
            if not _unchanged(generations):
                return None
            if snapshot is not None:
                snapshot.clear()
                snapshot.update(generations)
            return {"origin": origin, "failed_turn_id": turn["turn_id"], "failed_at": turn["at"], "message": PROMPT,
                    "signature": turn["signature"], "transcript_generation": list(generation),
                    "chain_sha256": hashlib.sha256(json.dumps(turns, sort_keys=True).encode()).hexdigest()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            return None

    def valid(self, proof, target, read_turn, *, snapshot=None):
        return bool(proof) and self.select(target, read_turn, snapshot=snapshot) == proof

    @staticmethod
    def snapshot_current(snapshot):
        try:
            return bool(snapshot) and _unchanged(snapshot)
        except (OSError, ValueError, TypeError):
            return False

    @staticmethod
    def matches_turn(proof, turn):
        try:
            return (isinstance(turn, dict) and turn.get("kind") == "task_complete"
                    and all(turn.get(key) == proof["origin"].get(key) for key in ("pid", "process_start", "session_id"))
                    and turn.get("turn_id") == proof.get("failed_turn_id") and turn.get("at") == proof.get("failed_at")
                    and turn.get("signature") == proof["signature"]
                    and list(_generation(Path(proof["origin"]["transcript"]))) == proof["transcript_generation"])
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def accepted(self, proof, attempt_id):
        try:
            record = self._ledger(proof["origin"]).get(attempt_id, {})
            return (record.get("phase") == "accepted"
                    and all(record.get(key) == value for key, value in proof.items()))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return False

    @staticmethod
    def _receipt_matches(ledger, proof, attempt_id, phase):
        record = ledger.get(attempt_id, {})
        return (record.get("phase") == phase
                and all(record.get(key) == value for key, value in proof.items())
                and (phase != "not_sent" or (type(record.get("io_started_at")) in {int, float}
                                            and record["io_started_at"] == 0))
                and not any(key != attempt_id and value.get("failed_turn_id") == proof["failed_turn_id"]
                            for key, value in ledger.items()))

    def receipt_matches(self, proof, attempt_id, phase):
        try:
            return self._receipt_matches(self._ledger(proof["origin"]), proof, attempt_id, phase)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return False

    @staticmethod
    def _zero_input_delivery(proof, attempt_id, read_delivery):
        """Bind a freshly read durable zero-input head to this original attempt.

        The caller holds the original surface/input lock. A timestamp missing
        from sends.json (or an unchanged rollout) is not proof of zero input:
        a process can die after host I/O and before publishing its receipt.
        """
        if not callable(read_delivery):
            raise RuntimeError("private check requires original durable zero-input proof")
        from ccc_delivery import DeliveryStore
        # Freeze the callback result before validating it. It must be read from
        # the delivery store, never reconstructed from mutable runtime state.
        data = json.dumps(read_delivery(), sort_keys=True, allow_nan=False)
        value = json.loads(data)
        surface_id, saved = DeliveryStore.validate(value)
        origin = proof["origin"]
        zero = saved.get("codex_input_not_sent", {})
        identity = zero.get("identity", {})
        if (surface_id != origin["surface_id"]
                or saved.get("send_attempt_id") != attempt_id
                or saved.get("delivery_status") != "retryable"
                or saved.get("codex_input_phase") != "input_not_sent"
                or saved.get("codex_private_check") != proof
                or saved.get("codex_goal_resume", False)
                or zero.get("attempt_id") != attempt_id
                or zero.get("private_check") != proof
                or not isinstance(identity, dict)
                or any(identity.get(key) != origin.get(key) for key in (
                    "workspace_id", "surface_id", "session_id", "pid", "process_start"))
                or identity.get("turn_id") != proof["failed_turn_id"]
                or identity.get("at") != proof["failed_at"]
                or not isinstance(identity.get("model_provider"), str)
                or not identity["model_provider"].strip()
                or type(identity.get("pid")) is not int or identity["pid"] <= 0
                or any(type(identity.get(key)) not in (int, float)
                       or not math.isfinite(identity[key]) or identity[key] <= 0
                       for key in ("process_start", "at"))):
            raise RuntimeError("private check zero-input proof belongs to another attempt or identity")
        turn_key = f"{identity['session_id']}:{identity['turn_id']}:{identity['at']}"
        if zero.get("turn_key") != turn_key or saved.get("codex_sent_turn_key") != turn_key:
            raise RuntimeError("private check zero-input proof belongs to another turn")
        return {"delivery_revision": saved["delivery_revision"],
                "delivery_sha256": hashlib.sha256(data.encode()).hexdigest()}

    def reserve(self, proof, attempt_id, *, reuse=False, read_delivery=None):
        target = proof["origin"]
        ledger = self._ledger(target)
        # A private retry needs the *same* attempt and the matching durable
        # zero-input receipt. A missing delivery proof, an old failed row or a
        # second attempt must never turn a partial two-store write into input.
        if (reuse and not self._receipt_matches(ledger, proof, attempt_id, "not_sent")) or (
                not reuse and (attempt_id in ledger or any(
                    r.get("failed_turn_id") == proof["failed_turn_id"] for r in ledger.values()))):
            raise RuntimeError("原短检查发送已有回执或尚待核验；不重复投递")
        if reuse:
            self._zero_input_delivery(proof, attempt_id, read_delivery)
        ledger[attempt_id] = {**proof, "phase": "intent", "at": time.time()}
        from cmux_codex_watch import atomic_write_json
        atomic_write_json(self._ledger_path(target), ledger)

    def begin_io(self, proof, attempt_id, at):
        """Persist the original input boundary before calling any transport.

        This is intent, not a claim that input arrived. Missing/failed ACKs keep
        the same attempt; only a separate durable zero-input proof can rearm it.
        """
        ledger = self._ledger(proof["origin"])
        if (not self._receipt_matches(ledger, proof, attempt_id, "intent")
                or type(at) not in (int, float) or not math.isfinite(at) or at <= 0
                or ledger[attempt_id].get("io_intent_at")):
            raise RuntimeError("private check input intent changed")
        ledger[attempt_id] = {**ledger[attempt_id], "io_intent_at": at}
        from cmux_codex_watch import atomic_write_json
        atomic_write_json(self._ledger_path(proof["origin"]), ledger)

    def rollback_pre_io(self, proof, attempt_id, *, read_delivery=None):
        """Retain the attempt; settle only explicit durable zero-input evidence.

        Missing evidence leaves the exact intent untouched. This also permits
        crash recovery between the delivery proof commit and private finish,
        without deleting or replacing the original attempt.
        """
        try:
            self.finish(proof, attempt_id, "not_sent", read_delivery=read_delivery)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return False
        return True

    def finish(self, proof, attempt_id, phase, *, io_started_at=0, read_delivery=None):
        target = proof["origin"]
        ledger = self._ledger(target)
        original = ledger.get(attempt_id)
        if not self._receipt_matches(ledger, proof, attempt_id, "intent"):
            raise RuntimeError("private check send receipt changed")
        zero = self._zero_input_delivery(proof, attempt_id, read_delivery) if phase == "not_sent" else None
        if zero is not None and (type(io_started_at) not in (int, float) or io_started_at != 0):
            raise RuntimeError("private zero-input receipt cannot contain an I/O start")
        ledger[attempt_id] = {**original, "phase": phase, "io_started_at": io_started_at, "finished_at": time.time()}
        if zero is not None:
            ledger[attempt_id]["zero_input_delivery"] = zero
        from cmux_codex_watch import atomic_write_json
        atomic_write_json(self._ledger_path(target), ledger)
