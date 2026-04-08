import hashlib
import json
import argparse
import re
import signal
import sqlite3
from pathlib import Path
from datetime import datetime, date, timedelta, timezone
from collections import Counter, defaultdict


def get_base_dir():
    return Path.home() / ".gemini" / "tmp"


def get_opencode_db_path():
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def parse_ts(ts_str):
    if not ts_str or ts_str == "Unknown":
        return None
    if isinstance(ts_str, (int, float)):
        return datetime.fromtimestamp(ts_str / 1000.0, tz=timezone.utc)
    try:
        # Handle formats like 2026-02-23T19:15:23.123Z
        return datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _resolve_gemini_hashes(
    unknown_hashes: set, additional_folders: list | None = None
) -> dict:
    """Return a {hash: path} map for hash-named Gemini project dirs.

    Pass 1: consult ~/.gemini/projects.json (maintained by gemini-cli).
    Pass 2: if additional_folders provided, scan each folder up to 2 levels
            deep and match sha256(path) against the remaining unknown hashes.
    """
    resolved = {}

    # Pass 1 — projects.json registry
    registry_path = Path.home() / ".gemini" / "projects.json"
    if registry_path.exists():
        try:
            data = json.loads(registry_path.read_text())
            for project_path in data.get("projects", {}).keys():
                h = hashlib.sha256(project_path.encode()).hexdigest()
                if h in unknown_hashes:
                    resolved[h] = project_path
        except Exception:
            pass

    # Pass 2 — user-supplied additional folders (2 levels deep)
    if additional_folders:
        remaining = unknown_hashes - set(resolved.keys())
        candidates: set[str] = set()
        for folder in additional_folders:
            p = Path(folder).expanduser().resolve()
            candidates.add(str(p))
            try:
                for child in p.iterdir():
                    if child.is_dir():
                        candidates.add(str(child))
                        try:
                            for grandchild in child.iterdir():
                                if grandchild.is_dir():
                                    candidates.add(str(grandchild))
                        except PermissionError:
                            pass
            except PermissionError:
                pass
        for candidate in candidates:
            h = hashlib.sha256(candidate.encode()).hexdigest()
            if h in remaining:
                resolved[h] = candidate
                remaining.discard(h)
                if not remaining:
                    break

    return resolved


def get_list_projects(additional_folders: list | None = None):
    base_dir = get_base_dir()
    projects = []

    # Collect hash-named dirs that lack a .project_root file so we can
    # attempt to resolve them before building the project list.
    unknown_hashes: set[str] = set()
    if base_dir.exists():
        for item in base_dir.iterdir():
            if (
                item.is_dir()
                and (item / "chats").exists()
                and not (item / ".project_root").exists()
            ):
                unknown_hashes.add(item.name)

    hash_to_path = _resolve_gemini_hashes(unknown_hashes, additional_folders)

    # path -> list of (item, chats_dir, project_name) tuples; used to merge
    # directories that resolve to the same project path (e.g. a legacy named
    # dir and a hash-named dir that both point to the same folder).
    path_to_entries: dict[str, list] = defaultdict(list)

    if base_dir.exists():
        for item in base_dir.iterdir():
            if item.is_dir():
                chats_dir = item / "chats"
                if chats_dir.exists():
                    project_root_file = item / ".project_root"
                    if project_root_file.exists():
                        project_path = project_root_file.read_text().strip()
                        project_name = item.name
                    elif item.name in hash_to_path:
                        project_path = hash_to_path[item.name]
                        project_name = Path(project_path).name
                    else:
                        project_path = "Unknown"
                        project_name = item.name

                    path_to_entries[project_path].append(
                        (item, chats_dir, project_name)
                    )

    for project_path, entries in path_to_entries.items():
        # Collect the union of session filenames across all storage dirs that
        # resolve to this project path, so duplicate dirs (e.g. a legacy named
        # dir alongside its hash-named counterpart) are not double-counted.
        unique_sessions: set[str] = set()
        for _, chats_dir, _ in entries:
            for f in chats_dir.glob("*.json"):
                unique_sessions.add(f.name)

        # Prefer a human-readable dir name (non-hex-looking) as the canonical
        # ID so that callers like list-sessions continue to work with a
        # recognisable name.  Fall back to the first entry.
        def _is_hash_name(name: str) -> bool:
            return len(name) == 64 and all(c in "0123456789abcdef" for c in name)

        canonical_item = entries[0][0]
        canonical_name = entries[0][2]
        for item, _, name in entries:
            if not _is_hash_name(item.name):
                canonical_item = item
                canonical_name = name
                break

        projects.append(
            {
                "name": canonical_name,
                "path": project_path,
                "sessions": len(unique_sessions),
                "id": f"gemini:{canonical_item.name}",
                # All storage-dir names (under ~/.gemini/tmp/) that map to this
                # project path.  Usually just one, but can be two when a legacy
                # named dir and a hash-named dir both exist for the same path.
                "dirs": [item.name for item, _, _ in entries],
            }
        )

    db_path = get_opencode_db_path()
    if db_path.exists():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            cursor = conn.cursor()
            cursor.execute("""
                SELECT p.id, p.worktree, COUNT(s.id) as session_count
                FROM project p
                LEFT JOIN session s ON p.id = s.project_id
                GROUP BY p.id
            """)
            for row in cursor.fetchall():
                pid, worktree, count = row
                # Use folder name as project name if available
                name = Path(worktree).name if worktree and worktree != "/" else pid
                projects.append(
                    {
                        "name": name,
                        "path": worktree,
                        "sessions": count,
                        "id": f"opencode:{pid}",
                    }
                )
            conn.close()
        except Exception as e:
            print(f"Error reading OpenCode database: {e}")

    return projects


def _get_gemini_chats_dirs(project: dict) -> list:
    """Return all chats-dir Paths for a Gemini project dict.

    A project may span multiple storage dirs (e.g. a legacy named dir and a
    hash-named counterpart).  The ``dirs`` key (added by get_list_projects)
    lists all of them; fall back to stripping the ``gemini:`` prefix from
    ``id`` when the key is absent (e.g. callers that built the dict manually).
    """
    base = get_base_dir()
    dir_names = project.get("dirs") or [project["id"].replace("gemini:", "")]
    return [base / d / "chats" for d in dir_names]


def get_opencode_sessions(project_id):
    db_path = get_opencode_db_path()
    sessions = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cursor = conn.cursor()

        # Get base session info
        cursor.execute(
            """
            SELECT s.id, s.time_created, s.time_updated, COUNT(DISTINCT m.id)
            FROM session s
            LEFT JOIN message m ON s.id = m.session_id
            WHERE s.project_id = ?
            GROUP BY s.id
        """,
            (project_id,),
        )

        base_sessions = cursor.fetchall()

        for sid, created, updated, msg_count in base_sessions:
            # Count native tool calls in messages
            cursor.execute(
                """
                SELECT SUM(json_array_length(json_extract(data, '$.tool_calls')))
                FROM message
                WHERE session_id = ? AND json_extract(data, '$.tool_calls') IS NOT NULL
            """,
                (sid,),
            )
            native_tool_count = cursor.fetchone()[0] or 0

            # Count structured tool parts or synthetic tool calls
            cursor.execute(
                """
                SELECT COUNT(*) 
                FROM part p
                WHERE p.session_id = ? 
                AND (
                    json_extract(p.data, '$.type') = 'tool'
                    OR (
                        json_extract(p.data, '$.synthetic') = 1
                        AND json_extract(p.data, '$.text') LIKE 'Called the % tool with the following input:%'
                    )
                )
            """,
                (sid,),
            )
            structured_tool_count = cursor.fetchone()[0] or 0

            # Use max to avoid double counting if both are present for same turns
            tool_count = max(native_tool_count, structured_tool_count)

            sessions.append(
                {
                    "file": sid,
                    "startTime": created,
                    "lastUpdated": updated,
                    "numMessages": msg_count,
                    "numTools": tool_count,
                }
            )
        conn.close()
    except Exception as e:
        print(f"Error reading OpenCode sessions: {e}")
    return sessions


def get_opencode_session_data(session_id):
    db_path = get_opencode_db_path()
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cursor = conn.cursor()
        # Get session meta
        cursor.execute(
            "SELECT time_created, time_updated FROM session WHERE id = ?", (session_id,)
        )
        meta = cursor.fetchone()
        if not meta:
            return None

        # Get messages
        cursor.execute(
            "SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created",
            (session_id,),
        )
        messages = []
        for mid, mdata_json in cursor.fetchall():
            mdata = json.loads(mdata_json)

            # Get parts (actual text)
            cursor.execute(
                "SELECT data FROM part WHERE message_id = ? ORDER BY time_created",
                (mid,),
            )
            part_data = [json.loads(p[0]) for p in cursor.fetchall()]

            # OpenCode part format is {"type": "text", "text": "..."}
            # We want to normalize this to something Gemini-like or at least consistent
            content = "\n".join(
                [p.get("text", "") for p in part_data if p.get("type") == "text"]
            )

            # Strip embedded file contents injected by OpenCode as synthetic
            # tool-result blocks.  The outer <content> tag always starts at the
            # beginning of a line; anchoring with ^ (re.MULTILINE) prevents
            # greedy matching from consuming inline occurrences of <content>
            # that appear inside source-code snippets within the block.
            content = re.sub(
                r"^<content>.*?</content>", "", content, flags=re.DOTALL | re.MULTILINE
            ).strip()

            # If the message recorded an API error (e.g. model not found / 404),
            # there will be no parts and content will be empty.  Surface the error
            # so the reader knows why the turn is blank.
            if not content and "error" in mdata:
                err = mdata["error"]
                err_data = err.get("data", {})
                msg = err_data.get("message") or err.get("name", "unknown error")
                status = err_data.get("statusCode", "")
                model_info = ""
                if "modelID" in mdata:
                    model_info = (
                        f" [{mdata.get('providerID', '?')}:{mdata.get('modelID', '?')}]"
                    )
                content = f"[API ERROR{model_info}: {status} {msg}]".strip()

            # If content is still empty and there is no 'completed' timestamp,
            # the message was interrupted before the model produced any tokens.
            if not content and not mdata.get("time", {}).get("completed"):
                model_info = ""
                if "modelID" in mdata:
                    model_info = (
                        f" [{mdata.get('providerID', '?')}:{mdata.get('modelID', '?')}]"
                    )
                content = f"[INTERRUPTED{model_info} — no output produced]"

            tool_calls = []

            # 1. Parse native tool_calls from message JSON (standard OpenAI format)
            if "tool_calls" in mdata:
                for tc in mdata["tool_calls"]:
                    func = tc.get("function", {})
                    tool_calls.append(
                        {
                            "name": func.get("name", "unknown"),
                            "status": "success",
                            "result": [],
                        }
                    )

            # 2. Parse tool calls from structured parts (OpenCode native format)
            for p in part_data:
                ptype = p.get("type")
                if ptype == "tool":
                    tool_name = p.get("tool")
                    if tool_name:
                        # Avoid duplicates
                        if not any(tc["name"] == tool_name for tc in tool_calls):
                            tool_calls.append(
                                {
                                    "name": tool_name,
                                    "status": p.get("state", {}).get(
                                        "status", "success"
                                    ),
                                    "result": [],
                                }
                            )
                elif p.get("synthetic"):
                    # Fallback for synthetic text-based tool calls.  Only match
                    # at the start of the text to avoid false positives when the
                    # tool *result* embeds source code that itself contains the
                    # pattern (e.g. main.py's own regex string).
                    text = p.get("text", "")
                    match = re.match(
                        r"Called the (.*?) tool with the following input:", text
                    )
                    if match:
                        tool_name = match.group(1).lower()
                        if not any(tc["name"] == tool_name for tc in tool_calls):
                            tool_calls.append(
                                {"name": tool_name, "status": "success", "result": []}
                            )

            # If content is still empty (no text parts, no API error) but the
            # model made tool calls, mark the turn so the renderer can print it
            # inline without a separator block.
            tool_only = not content and bool(tool_calls)

            messages.append(
                {
                    "type": mdata.get("role", "unknown"),
                    "timestamp": mdata.get("time", {}).get("created"),
                    "content": content,
                    "tokens": mdata.get("tokens", {}),
                    "toolCalls": tool_calls,
                    "tool_only": tool_only,
                }
            )

        conn.close()
        return {"startTime": meta[0], "lastUpdated": meta[1], "messages": messages}
    except Exception as e:
        print(f"Error reading OpenCode session data: {e}")
        return None


def get_session_data(project_id, session_file, _project_dict=None):
    if project_id.startswith("opencode:"):
        return get_opencode_session_data(session_file)

    # Use the full project dict (with "dirs") when available so we search all
    # storage dirs for this project.  When not provided, look it up so that
    # callers like show_session (which only have the id string) still find
    # sessions that live in a merged/hash dir.
    if _project_dict is None:
        all_projects = get_list_projects()
        _project_dict = next(
            (p for p in all_projects if p["id"] == project_id),
            {"id": project_id},
        )

    for chats_dir in _get_gemini_chats_dirs(_project_dict):
        session_path = chats_dir / session_file
        if session_path.exists():
            with open(session_path, "r") as f:
                return json.load(f)
    return None


def format_content(content):
    if isinstance(content, list):
        content_str = ""
        for block in content:
            if isinstance(block, dict):
                content_str += block.get("text", "")
            else:
                content_str += str(block)
        return content_str
    return str(content)


def get_clean_message_content(msg):
    # For OpenCode, content is already a string in our normalization
    if isinstance(msg.get("content"), str):
        return msg["content"]

    mtype = msg.get("type", "unknown").upper()
    content = format_content(msg.get("content", ""))

    if mtype == "USER" and "displayContent" in msg:
        disp = msg["displayContent"]
        if isinstance(disp, list):
            content = "\n".join(
                [b.get("text", "") for b in disp if isinstance(b, dict)]
            )
    return content


def list_sessions(project_id):
    if project_id.startswith("opencode:"):
        pid = project_id.replace("opencode:", "")
        sessions = get_opencode_sessions(pid)
    else:
        # Build a minimal project dict so _get_gemini_chats_dirs works even
        # when the caller passes a bare "gemini:<name>" id (no "dirs" key).
        # get_list_projects would have the full dict, but list_sessions is also
        # called directly from the CLI with just the id string.
        proj = next(
            (p for p in get_list_projects() if p["id"] == project_id),
            {"id": project_id},
        )
        chats_dirs = _get_gemini_chats_dirs(proj)

        if not any(d.exists() for d in chats_dirs):
            print(f"Error: No sessions found for project {project_id}")
            return

        # Collect union of sessions across all storage dirs (deduplicated by filename).
        seen: set[str] = set()
        sessions = []
        for chats_dir in chats_dirs:
            if not chats_dir.exists():
                continue
            for f in chats_dir.glob("*.json"):
                if f.name in seen:
                    continue
                seen.add(f.name)
                try:
                    with open(f, "r") as j:
                        data = json.load(j)
                        messages = data.get("messages", [])
                        num_tools = sum(
                            len(msg.get("toolCalls", [])) for msg in messages
                        )
                        sessions.append(
                            {
                                "file": f.name,
                                "startTime": data.get("startTime", "Unknown"),
                                "lastUpdated": data.get("lastUpdated", "Unknown"),
                                "numMessages": len(messages),
                                "numTools": num_tools,
                            }
                        )
                except Exception as e:
                    print(f"Error reading {f}: {e}")

    print(
        f"{'Session File':<40} {'Messages':<10} {'Tools':<10} {'Started':<25} {'Last Updated'}"
    )
    print("-" * 120)
    for s in sorted(
        sessions,
        key=lambda x: str(parse_ts(x["startTime"])) if parse_ts(x["startTime"]) else "",
        reverse=True,
    ):
        started = parse_ts(s["startTime"])
        updated = parse_ts(s["lastUpdated"])
        num_tools = s.get("numTools", 0)
        print(
            f"{s['file']:<40} {s['numMessages']:<10} {num_tools:<10} {str(started) if started else 'Unknown':<25} {str(updated) if updated else 'Unknown'}"
        )


def render_message(msg, show_tools=False):
    """Print a single message to stdout, handling all blank-turn cases.

    Shared by show_session and generate_daily_digest so blank-turn logic
    (tool-only turns, API errors, interrupted turns) is applied consistently.

    Parameters
    ----------
    msg:        normalised message dict (same format returned by get_session_data)
    show_tools: if True, print Gemini tool-call details after the turn
    """
    mtype = msg.get("type", "unknown").upper()
    content = get_clean_message_content(msg)
    timestamp = msg.get("timestamp", "")
    tool_calls = msg.get("toolCalls", [])

    # --- blank-turn detection (works for both Gemini and OpenCode) -----------
    # Tool-only turn: content is empty but tool calls exist.
    # For OpenCode this is flagged explicitly; for Gemini we infer it.
    if not content and tool_calls:
        names = ", ".join(tc["name"] for tc in tool_calls)
        print(f"\n[{timestamp}] {mtype}: TOOL {names}")
        return

    # --- normal turn ---------------------------------------------------------
    print(f"\n[{timestamp}] {mtype}:")
    print("-" * 20)
    print(content)

    if mtype == "GEMINI":
        if "thoughts" in msg:
            print("\n  Thoughts:")
            for thought in msg["thoughts"]:
                print(f"  * {thought.get('subject')}: {thought.get('description')}")

        if show_tools and tool_calls:
            print("\n  Tool Calls:")
            for tool in tool_calls:
                print(f"  > Tool: {tool.get('name')} (Status: {tool.get('status')})")


def show_session(project_id, session_file, show_tools=False):
    data = get_session_data(project_id, session_file)
    if not data:
        print(f"Error: Session file {session_file} not found.")
        return

    print(f"Project: {project_id}")
    print(f"Session: {session_file}")
    print("=" * 100)

    for msg in data.get("messages", []):
        render_message(msg, show_tools=show_tools)


def generate_daily_digest(target_date=None):
    today = target_date or date.today()
    today_str = today.isoformat()
    projects = get_list_projects()
    project_map = {p["id"]: p for p in projects}

    digest = defaultdict(list)
    daily_tokens = Counter()
    daily_errors = 0
    project_durations = defaultdict(timedelta)
    project_sessions = Counter()
    project_tool_counts = Counter()
    all_timestamps = []
    daily_tool_usage = Counter()

    for p in projects:
        pid = p["id"]
        session_files = []

        if pid.startswith("opencode:"):
            raw_pid = pid.replace("opencode:", "")
            session_files = [s["file"] for s in get_opencode_sessions(raw_pid)]
        else:
            seen_files: set[str] = set()
            for chats_dir in _get_gemini_chats_dirs(p):
                if chats_dir.exists():
                    for f in chats_dir.glob("*.json"):
                        seen_files.add(f.name)
            session_files = list(seen_files)

        for sf in session_files:
            data = get_session_data(pid, sf, _project_dict=p)
            if not data:
                continue

            ts_today = []
            session_tool_count = 0
            for msg in data.get("messages", []):
                ts = parse_ts(msg.get("timestamp"))
                if ts and ts.date() == today:
                    ts_today.append(ts)
                    all_timestamps.append(ts)
                    msg["_session_file"] = sf
                    digest[pid].append(msg)

                    tokens = msg.get("tokens", {})
                    if tokens:
                        for k, v in tokens.items():
                            if isinstance(v, (int, float)):
                                daily_tokens[k] += v

                    for tool in msg.get("toolCalls", []):
                        provider = pid.split(":")[0]
                        name = f"{provider}:{tool.get('name', 'unknown')}"
                        daily_tool_usage[name] += 1
                        session_tool_count += 1

                        if tool.get("status") != "success":
                            daily_errors += 1
                        for res in tool.get("result", []):
                            func_res = res.get("functionResponse", {})
                            if func_res.get("isError"):
                                daily_errors += 1

            if ts_today:
                project_durations[pid] += max(ts_today) - min(ts_today)
                project_sessions[pid] += 1
                project_tool_counts[pid] += session_tool_count

    if not digest:
        print(f"No activity found for {today_str}.")
        return

    print(f"DAILY DIGEST - {today_str}")
    print("=" * 80)

    if all_timestamps:
        first = min(all_timestamps)
        last = max(all_timestamps)
        print(f"First Activity: {first.strftime('%H:%M:%S')}")
        print(f"Last Activity:  {last.strftime('%H:%M:%S')}")
        print(f"Work Day Span:  {last - first}")

    total_sessions = sum(project_sessions.values())
    total_duration = sum(project_durations.values(), timedelta())
    total_tools = sum(project_tool_counts.values())

    print(f"Total Sessions: {total_sessions}")
    print(f"Cumulative Project Time: {total_duration}")
    print(f"Total Errors: {daily_errors}")
    print(f"Total Tool Calls: {total_tools}")

    print("\nMetrics per Project:")
    print(f"{'Project ID':<40} {'Sessions':<10} {'Tools':<10} {'Duration'}")
    print("-" * 80)
    for pid in sorted(
        project_durations.keys(), key=lambda x: project_durations[x], reverse=True
    ):
        p = project_map[pid]
        display_id = f"{pid.split(':')[0]}:{p['name']}"
        print(
            f"{display_id:<40} {project_sessions[pid]:<10} {project_tool_counts[pid]:<10} {project_durations[pid]}"
        )

    if daily_tool_usage:
        print("\nDaily Tool Usage Breakdown:")
        for name, count in daily_tool_usage.most_common():
            print(f"  {name:<40}: {count}")

    if daily_tokens:
        print("\nTotal Invoiced Tokens (Cumulative across all turns):")
        token_labels = {
            "input": "Input Tokens",
            "output": "Output Tokens",
            "cached": "Cached Tokens",
            "thoughts": "Thought Tokens",
            "tool": "Tool Tokens",
            "total": "Grand Total",
        }
        for k, v in daily_tokens.items():
            label = token_labels.get(k, k.capitalize())
            print(f"  {label:<20}: {v:,}")

    for pid, messages in sorted(digest.items()):
        p = project_map[pid]
        display_id = f"{pid.split(':')[0]}:{p['name']}"
        print(f"\nPROJECT: {display_id}")
        print("-" * 40)

        # Group user messages by session file, preserving order of first appearance.
        sessions_seen: list[str] = []
        sessions_map: dict[str, list[str]] = {}
        for m in messages:
            if m.get("type", "").lower() != "user":
                continue
            sf = m.get("_session_file", "unknown")
            text = get_clean_message_content(m).strip()
            first_line = text.split("\n")[0]
            if sf not in sessions_map:
                sessions_seen.append(sf)
                sessions_map[sf] = []
            if first_line:
                sessions_map[sf].append(first_line)

        if sessions_seen:
            print("Topics discussed:")
            for sf in sessions_seen:
                topics = " | ".join(sessions_map[sf])
                print(f"  * {topics}")
                print(f"    -> python main.py show-session {pid} {sf}")

        print("\n" + "=" * 80)


def show_stats(project_id=None, session_file=None):
    total_tokens = Counter()
    tool_counts = Counter()
    mcp_tool_counts = Counter()
    total_sessions = 0
    total_messages = 0
    total_duration = timedelta()
    error_count = 0

    target_projects = []
    if project_id:
        target_projects = [p for p in get_list_projects() if p["id"] == project_id]
    else:
        target_projects = get_list_projects()

    for p in target_projects:
        pid = p["id"]
        session_files = []

        if session_file:
            session_files = [session_file]
        else:
            if pid.startswith("opencode:"):
                raw_pid = pid.replace("opencode:", "")
                session_files = [s["file"] for s in get_opencode_sessions(raw_pid)]
            else:
                seen_files: set[str] = set()
                for chats_dir in _get_gemini_chats_dirs(p):
                    if chats_dir.exists():
                        for f in chats_dir.glob("*.json"):
                            seen_files.add(f.name)
                session_files = list(seen_files)

        for sf in session_files:
            data = get_session_data(pid, sf, _project_dict=p)
            if not data:
                continue

            total_sessions += 1
            messages = data.get("messages", [])
            total_messages += len(messages)

            # Duration
            start = parse_ts(data.get("startTime"))
            end = parse_ts(data.get("lastUpdated"))
            if start and end:
                total_duration += end - start

            for msg in messages:
                tokens = msg.get("tokens", {})
                if tokens:
                    for k, v in tokens.items():
                        if isinstance(v, (int, float)):
                            total_tokens[k] += v

                for tool in msg.get("toolCalls", []):
                    name = tool.get("name", "unknown")
                    if "_" in name:
                        mcp_tool_counts[name] += 1
                    else:
                        tool_counts[name] += 1

                    if tool.get("status") != "success":
                        error_count += 1
                    else:
                        for res in tool.get("result", []):
                            func_res = res.get("functionResponse", {})
                            if func_res.get("isError"):
                                error_count += 1
                            elif "response" in func_res and isinstance(
                                func_res["response"], dict
                            ):
                                if (
                                    func_res["response"].get("exit_code")
                                    and func_res["response"].get("exit_code") != 0
                                ):
                                    error_count += 1

    print(
        f"Statistics for {'Session ' + session_file if session_file else ('Project ' + project_id if project_id else 'All Projects')}"
    )
    print("=" * 60)
    print(f"Total Sessions: {total_sessions}")
    print(f"Total Messages: {total_messages}")
    print(f"Total Time Spent: {total_duration}")
    print(f"Total Errors: {error_count}")

    if total_tokens:
        print("\nToken Usage:")
        token_labels = {
            "input": "Input Tokens",
            "output": "Output Tokens",
            "cached": "Cached Tokens",
            "thoughts": "Thought Tokens",
            "tool": "Tool Tokens",
            "total": "Grand Total",
        }
        for k, v in total_tokens.items():
            label = token_labels.get(k, k.capitalize())
            print(f"  {label:<20}: {v:,}")

    if tool_counts:
        print("\nBuilt-in Tool Usage:")
        for k, v in tool_counts.most_common():
            print(f"  {k:<25}: {v}")

    if mcp_tool_counts:
        print("\nMCP Tool Usage:")
        for k, v in mcp_tool_counts.most_common():
            print(f"  {k:<25}: {v}")


def search_history(query, project_id=None, user_only=False, full_content=False):
    try:
        pattern = re.compile(query, re.IGNORECASE)
    except re.error as e:
        print(f"Error: Invalid regex pattern: {e}")
        return
    results = []

    target_projects = []
    if project_id:
        target_projects = [p for p in get_list_projects() if p["id"] == project_id]
    else:
        target_projects = get_list_projects()

    for p in target_projects:
        pid = p["id"]
        session_files = []

        if pid.startswith("opencode:"):
            raw_pid = pid.replace("opencode:", "")
            session_files = [s["file"] for s in get_opencode_sessions(raw_pid)]
        else:
            seen_files: set[str] = set()
            for chats_dir in _get_gemini_chats_dirs(p):
                if chats_dir.exists():
                    for f in chats_dir.glob("*.json"):
                        seen_files.add(f.name)
            session_files = list(seen_files)

        for sf in session_files:
            data = get_session_data(pid, sf, _project_dict=p)
            if not data:
                continue

            for msg in data.get("messages", []):
                if user_only and msg.get("type", "").lower() != "user":
                    continue

                content = get_clean_message_content(msg)
                if pattern.search(content):
                    results.append(
                        {
                            "project": pid,
                            "session": sf,
                            "timestamp": msg.get("timestamp"),
                            "type": msg.get("type"),
                            "content": content,
                        }
                    )

    print(f"Search results for '{query}':")
    print("=" * 80)
    for r in results:
        ts = parse_ts(r["timestamp"])
        ts_display = ts if ts else (r["timestamp"] if r["timestamp"] else "Unknown")
        print(
            f"[{ts_display}] {r['project']} / {r['session']} ({r['type']})"
        )
        if full_content:
            lines = r["content"].split("\n")
            print(f"  > {lines[0]}")
            for line in lines[1:]:
                print(f"    {line}")
        else:
            snippet = r["content"].replace("\n", " ")[:100]
            print(f"  > {snippet}...")
        print("-" * 40)
    print(f"Found {len(results)} matches.")


def show_opencode_metrics():
    db_path = get_opencode_db_path()
    if not db_path.exists():
        print("OpenCode database not found.")
        return

    print("OpenCode Token & Cost Metrics")
    print("=" * 60)

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cursor = conn.cursor()

        # Aggregate tokens by model
        cursor.execute("""
            SELECT 
                json_extract(data, '$.modelID') as model,
                SUM(json_extract(data, '$.tokens.input')) as input_tokens,
                SUM(json_extract(data, '$.tokens.output')) as output_tokens,
                SUM(json_extract(data, '$.tokens.total')) as total_tokens,
                SUM(json_extract(data, '$.cost')) as total_cost
            FROM message
            WHERE json_extract(data, '$.tokens.total') > 0
            GROUP BY model
            ORDER BY total_tokens DESC
        """)

        print(f"{'Model':<30} {'Input':<10} {'Output':<10} {'Total':<10} {'Cost'}")
        print("-" * 75)

        grand_total_tokens = 0
        grand_total_cost = 0.0

        for row in cursor.fetchall():
            model, inp, out, total, cost = row
            model = model if model else "Unknown"
            inp = inp if inp else 0
            out = out if out else 0
            total = total if total else 0
            cost = cost if cost else 0.0

            print(f"{model:<30} {inp:<10} {out:<10} {total:<10} ${cost:.4f}")
            grand_total_tokens += total
            grand_total_cost += cost

        print("-" * 75)
        print(
            f"{'GRAND TOTAL':<30} {'':<10} {'':<10} {grand_total_tokens:<10} ${grand_total_cost:.4f}"
        )

        conn.close()
    except Exception as e:
        print(f"Error reading metrics from OpenCode: {e}")


def main():
    parser = argparse.ArgumentParser(
        description="LLM History & Metrics Parser (Gemini & OpenCode)"
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    subparsers.required = True

    # list-projects
    p_list_projects = subparsers.add_parser(
        "list-projects",
        help="List all known projects",
    )
    p_list_projects.add_argument(
        "--additional-folders",
        nargs="+",
        metavar="DIR",
        help="Extra folders to scan (2 levels deep) when resolving hash-named Gemini projects",
    )

    # list-sessions
    p_list_sessions = subparsers.add_parser(
        "list-sessions",
        help="List sessions for a project",
    )
    p_list_sessions.add_argument("project", type=str, help="Project ID")

    # show-session
    p_show_session = subparsers.add_parser(
        "show-session",
        help="Show the messages of a session",
    )
    p_show_session.add_argument("project", type=str, help="Project ID")
    p_show_session.add_argument("session", type=str, help="Session filename/ID")
    p_show_session.add_argument(
        "--show-tools", action="store_true", help="Include tool calls in output"
    )

    # stats
    p_stats = subparsers.add_parser(
        "stats",
        help="Show token and tool-usage statistics",
    )
    p_stats.add_argument(
        "--project", type=str, default=None, help="Limit to a project ID"
    )
    p_stats.add_argument(
        "--session", type=str, default=None, help="Limit to a session filename/ID"
    )

    # search
    p_search = subparsers.add_parser(
        "search",
        help="Full-text search across session history",
    )
    p_search.add_argument("query", type=str, help="Regex search query")
    p_search.add_argument(
        "--project", type=str, default=None, help="Limit search to a project ID"
    )
    p_search.add_argument(
        "-u",
        "--user-only",
        action="store_true",
        help="Only search within user prompts",
    )
    p_search.add_argument(
        "-f",
        "--full-content",
        action="store_true",
        help="Print the full message content instead of a one-line snippet",
    )

    # daily-digest
    p_digest = subparsers.add_parser(
        "daily-digest",
        help="Generate a digest of work done on a given day",
    )
    p_digest.add_argument(
        "date",
        nargs="?",
        default="today",
        help="Date to digest in YYYY-MM-DD format (default: today)",
    )

    # opencode-metrics
    subparsers.add_parser(
        "opencode-metrics",
        help="Show detailed OpenCode token and cost metrics",
    )

    args = parser.parse_args()

    if args.command == "list-projects":
        projects = get_list_projects(args.additional_folders)
        if not projects:
            print("No project history found.")
            return
        print(f"{'Name':<35} {'Sessions':<10} {'Project ID':<55} {'Path'}")
        print("-" * 140)
        for p in sorted(projects, key=lambda x: x["sessions"], reverse=True):
            display_name = f"{p['id'].split(':')[0]}:{p['name']}"
            print(f"{display_name:<35} {p['sessions']:<10} {p['id']:<55} {p['path']}")

    elif args.command == "list-sessions":
        list_sessions(args.project)

    elif args.command == "show-session":
        show_session(args.project, args.session, args.show_tools)

    elif args.command == "stats":
        show_stats(args.project, args.session)

    elif args.command == "search":
        search_history(args.query, args.project, args.user_only, args.full_content)

    elif args.command == "daily-digest":
        target_date = date.today()
        if args.date != "today":
            try:
                target_date = date.fromisoformat(args.date)
            except ValueError:
                print(f"Error: Invalid date format '{args.date}'. Use YYYY-MM-DD.")
                return
        generate_daily_digest(target_date)

    elif args.command == "opencode-metrics":
        show_opencode_metrics()


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    main()
