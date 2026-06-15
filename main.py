import hashlib
import json
import argparse
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path
from datetime import datetime, date, timedelta, timezone
from collections import Counter, defaultdict



# ============================================================
# Copilot CLI provider — constants
# ============================================================

# Token rates in USD per million tokens (from github.com/DamianEdwards/copilot-cli-cost)
COPILOT_RATES = {
    "gpt-5-mini":        {"input": 0.25,  "cached_input": 0.025,  "cache_write": 0.0,    "output": 2.0},
    "gpt-5.3-codex":     {"input": 1.75,  "cached_input": 0.175,  "cache_write": 0.0,    "output": 14.0},
    "gpt-5.4":           {"input": 2.5,   "cached_input": 0.25,   "cache_write": 0.0,    "output": 15.0,
                          "long_context": {"threshold": 272_000, "input": 5.0,  "cached_input": 0.5,  "output": 22.5}},
    "gpt-5.4-mini":      {"input": 0.75,  "cached_input": 0.075,  "cache_write": 0.0,    "output": 4.5},
    "gpt-5.4-nano":      {"input": 0.2,   "cached_input": 0.02,   "cache_write": 0.0,    "output": 1.25},
    "gpt-5.5":           {"input": 5.0,   "cached_input": 0.5,    "cache_write": 0.0,    "output": 30.0,
                          "long_context": {"threshold": 272_000, "input": 10.0, "cached_input": 1.0,  "output": 45.0}},
    "claude-haiku-4.5":  {"input": 1.0,   "cached_input": 0.1,    "cache_write": 1.25,   "output": 5.0},
    "claude-sonnet-4":   {"input": 3.0,   "cached_input": 0.3,    "cache_write": 3.75,   "output": 15.0},
    "claude-sonnet-4.5": {"input": 3.0,   "cached_input": 0.3,    "cache_write": 3.75,   "output": 15.0},
    "claude-sonnet-4.6": {"input": 3.0,   "cached_input": 0.3,    "cache_write": 3.75,   "output": 15.0},
    "claude-opus-4.5":   {"input": 5.0,   "cached_input": 0.5,    "cache_write": 6.25,   "output": 25.0},
    "claude-opus-4.6":   {"input": 5.0,   "cached_input": 0.5,    "cache_write": 6.25,   "output": 25.0},
    "claude-opus-4.7":   {"input": 5.0,   "cached_input": 0.5,    "cache_write": 6.25,   "output": 25.0},
    "claude-opus-4.8":   {"input": 5.0,   "cached_input": 0.5,    "cache_write": 6.25,   "output": 25.0},
    "claude-fable-5":    {"input": 10.0,  "cached_input": 1.0,    "cache_write": 12.5,   "output": 50.0},
    "gemini-2.5-pro":    {"input": 1.25,  "cached_input": 0.125,  "cache_write": 0.0,    "output": 10.0},
    "gemini-3-flash":    {"input": 0.5,   "cached_input": 0.05,   "cache_write": 0.0,    "output": 3.0},
    "gemini-3.1-pro":    {"input": 2.0,   "cached_input": 0.2,    "cache_write": 0.0,    "output": 12.0,
                          "long_context": {"threshold": 200_000, "input": 4.0,  "cached_input": 0.4,  "output": 18.0}},
    "gemini-3.5-flash":  {"input": 1.5,   "cached_input": 0.15,   "cache_write": 0.0,    "output": 9.0},
    "mai-code-1-flash":  {"input": 0.75,  "cached_input": 0.075,  "cache_write": 0.0,    "output": 4.5},
    "raptor-mini":       {"input": 0.25,  "cached_input": 0.025,  "cache_write": 0.0,    "output": 2.0},
}

COPILOT_MODEL_ALIASES = {
    "gpt-5 mini":         "gpt-5-mini",
    "gpt-5.4 mini":       "gpt-5.4-mini",
    "gpt-5.4 nano":       "gpt-5.4-nano",
    "claude haiku 4.5":   "claude-haiku-4.5",
    "claude sonnet 4":    "claude-sonnet-4",
    "claude sonnet 4.5":  "claude-sonnet-4.5",
    "claude sonnet 4.6":  "claude-sonnet-4.6",
    "claude opus 4.5":    "claude-opus-4.5",
    "claude opus 4.6":    "claude-opus-4.6",
    "claude opus 4.7":    "claude-opus-4.7",
    "claude opus 4.8":    "claude-opus-4.8",
    "claude fable 5":     "claude-fable-5",
    "gemini 2.5 pro":     "gemini-2.5-pro",
    "gemini 3 flash":     "gemini-3-flash",
    "gemini 3.1 pro":     "gemini-3.1-pro",
    "gemini 3.5 flash":   "gemini-3.5-flash",
    "goldeneye":          "mai-code-1-flash",
    "mai code 1 flash":   "mai-code-1-flash",
    "raptor mini":        "raptor-mini",
}

# Monthly AI credit allotments per plan (base + promotional until 2026-09-01)
COPILOT_PLAN_CREDITS = {
    "free":       0,
    "pro":        1500,    # 1000 base + 500 flex
    "pro-plus":   7000,    # 3900 base + 3100 flex
    "max":        20000,   # 10000 base + 10000 flex
    "business":   3000,    # 1900 base + 1100 promotional
    "enterprise": 7000,    # 3900 base + 3100 promotional
    "student":    0,
}

COPILOT_AI_CREDIT_USD = 0.01  # 1 AI credit = $0.01 USD


# ============================================================
# Copilot CLI provider — helper functions
# ============================================================

def get_copilot_session_state_dir():
    return Path.home() / ".copilot" / "session-state"


def get_copilot_live_sessions_dir():
    return Path.home() / ".cache" / "copilot-cli-cost" / "live-sessions"


def get_copilot_subscription():
    """Read cached subscription info (plan, login) written by copilot-cli-cost."""
    p = Path.home() / ".cache" / "copilot-cli-cost" / "current-subscription.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception:
        return {}


def parse_workspace_yaml(path):
    """Parse the simple flat key: value YAML used by Copilot CLI workspace files."""
    result = {}
    try:
        for line in Path(path).read_text().splitlines():
            m = re.match(r'^([A-Za-z0-9_-]+):\s*(.*)$', line.strip())
            if m:
                k = m.group(1)
                v = m.group(2).strip().strip('\'"')
                result[k] = v
    except Exception:
        pass
    return result


def normalize_copilot_model_id(model: str) -> str:
    """Normalize a raw model name to the canonical key used in COPILOT_RATES."""
    raw = str(model or "").strip().lower()
    if raw in COPILOT_MODEL_ALIASES:
        return COPILOT_MODEL_ALIASES[raw]
    normalized = re.sub(r'\s+', '-', raw)
    if normalized in COPILOT_RATES:
        return normalized
    # Prefix match: pick the longest key that is a prefix of normalized
    matches = [
        k for k in COPILOT_RATES
        if normalized == k
        or normalized.startswith(k + '-')
        or normalized.startswith(k + '(')
    ]
    return sorted(matches, key=len, reverse=True)[0] if matches else normalized


def get_copilot_rate(model_id: str, input_tokens: int = 0) -> dict | None:
    """Return the applicable rate dict for a model (respects long-context tier)."""
    rate = COPILOT_RATES.get(model_id)
    if rate is None:
        return None
    lc = rate.get("long_context")
    if lc and input_tokens > lc["threshold"]:
        return {"input": lc["input"], "cached_input": lc["cached_input"],
                "cache_write": rate.get("cache_write", 0.0), "output": lc["output"]}
    return rate


def calculate_copilot_cost(model_usage: list) -> dict:
    """
    Calculate USD cost and AI credits from a list of per-model usage dicts.

    Each item should have:
      model, inputTokens, cachedInputTokens, cacheWriteTokens, outputTokens
    Optionally:
      totalNanoAiu  — if present, used directly instead of token-rate estimate.

    Returns {"total_usd", "ai_credits", "model_breakdown"}.
    """
    M = 1_000_000
    breakdown = []
    total_usd = 0.0

    for u in model_usage:
        model_id = normalize_copilot_model_id(u.get("model", ""))
        nano_aiu = u.get("totalNanoAiu")

        if nano_aiu is not None and nano_aiu > 0:
            item_usd = round((nano_aiu / 1_000_000_000) * COPILOT_AI_CREDIT_USD, 6)
            ai_credits = round(nano_aiu / 1_000_000_000, 6)
            source = "copilot-aiu"
        else:
            input_tok    = int(u.get("inputTokens", 0) or 0)
            cached_in    = int(u.get("cachedInputTokens", 0) or 0)
            cache_write  = int(u.get("cacheWriteTokens", 0) or 0)
            output_tok   = int(u.get("outputTokens", 0) or 0)
            uncached_in  = max(input_tok - cached_in, 0)

            rate = get_copilot_rate(model_id, input_tok)
            if rate:
                item_usd = round(
                    (uncached_in  / M) * rate["input"]
                    + (cached_in   / M) * rate["cached_input"]
                    + (cache_write / M) * rate.get("cache_write", 0.0)
                    + (output_tok  / M) * rate["output"],
                    6,
                )
            else:
                item_usd = 0.0
            ai_credits = round(item_usd / COPILOT_AI_CREDIT_USD, 6)
            source = "token-rate-estimate"

        total_usd += item_usd
        breakdown.append({
            "model":               model_id,
            "display_name":        u.get("model", model_id),
            "requests":            int(u.get("requests", 0) or 0),
            "input_tokens":        int(u.get("inputTokens", 0) or 0),
            "cached_input_tokens": int(u.get("cachedInputTokens", 0) or 0),
            "output_tokens":       int(u.get("outputTokens", 0) or 0),
            "total_usd":           item_usd,
            "ai_credits":          ai_credits,
            "source":              source,
        })

    total_usd = round(total_usd, 6)
    return {
        "total_usd":       total_usd,
        "ai_credits":      round(total_usd / COPILOT_AI_CREDIT_USD, 6),
        "model_breakdown": breakdown,
    }


def get_copilot_live_snapshot(session_id: str) -> dict | None:
    """Read the live cost snapshot written by the copilot-cli-cost statusline bridge."""
    path = get_copilot_live_sessions_dir() / f"{session_id}.json"
    try:
        return json.loads(path.read_text()) if path.exists() else None
    except Exception:
        return None


def get_copilot_projects():
    """Return all Copilot CLI projects, grouped by cwd directory."""
    state_dir = get_copilot_session_state_dir()
    if not state_dir.exists():
        return []

    cwd_to_sessions: dict[str, list[str]] = defaultdict(list)
    for session_dir in state_dir.iterdir():
        if not session_dir.is_dir():
            continue
        ws = parse_workspace_yaml(session_dir / "workspace.yaml")
        cwd = ws.get("cwd") or "unknown"
        cwd_to_sessions[cwd].append(session_dir.name)

    projects = []
    seen_names: Counter = Counter(Path(c).name for c in cwd_to_sessions)

    for cwd, session_ids in sorted(cwd_to_sessions.items()):
        base = Path(cwd).name if cwd != "unknown" else "unknown"
        # Disambiguate with parent dir when two projects share a basename
        if seen_names[base] > 1 and cwd != "unknown":
            disambig = Path(cwd).parent.name
            proj_id = f"copilot:{disambig}-{base}"
        else:
            proj_id = f"copilot:{base}"

        projects.append({
            "name":    base,
            "path":    cwd,
            "_cwd":    cwd,
            "sessions": len(session_ids),
            "id":      proj_id,
        })
    return projects


def _get_copilot_project(project_id: str) -> dict | None:
    return next((p for p in get_copilot_projects() if p["id"] == project_id), None)


def get_copilot_sessions_for_cwd(cwd: str) -> list[dict]:
    """List all Copilot CLI sessions under a given cwd, newest first."""
    state_dir = get_copilot_session_state_dir()
    if not state_dir.exists():
        return []

    sessions = []
    for session_dir in state_dir.iterdir():
        if not session_dir.is_dir():
            continue
        ws = parse_workspace_yaml(session_dir / "workspace.yaml")
        if ws.get("cwd") != cwd:
            continue

        session_id = session_dir.name
        num_messages = num_tools = 0
        events_path = session_dir / "events.jsonl"
        if events_path.exists():
            try:
                for line in events_path.read_text().splitlines():
                    if not line.strip():
                        continue
                    e = json.loads(line)
                    t = e.get("type", "")
                    if t in ("user.message", "assistant.message"):
                        num_messages += 1
                    elif t == "tool.execution_start":
                        num_tools += 1
            except Exception:
                pass

        sessions.append({
            "file":        session_id,
            "startTime":   ws.get("created_at"),
            "lastUpdated": ws.get("updated_at"),
            "numMessages": num_messages,
            "numTools":    num_tools,
            "name":        ws.get("name") or ws.get("summary") or "",
        })

    return sorted(sessions, key=lambda s: str(s.get("startTime") or ""), reverse=True)


def get_copilot_session_data(session_id: str) -> dict | None:
    """
    Parse a Copilot CLI session from events.jsonl into the common message format.
    Returns a dict with keys: startTime, lastUpdated, messages.
    """
    state_dir = get_copilot_session_state_dir()
    session_dir = state_dir / session_id
    events_path = session_dir / "events.jsonl"
    if not events_path.exists():
        return None

    ws = parse_workspace_yaml(session_dir / "workspace.yaml")

    # First pass: collect tool execution results (success/error) by toolCallId
    tool_results: dict[str, bool] = {}
    raw_events = []
    try:
        for line in events_path.read_text().splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            raw_events.append(e)
            if e.get("type") == "tool.execution_complete":
                d = e.get("data", {})
                tcid = d.get("toolCallId", "")
                if tcid:
                    tool_results[tcid] = bool(d.get("success", True))
    except Exception as err:
        print(f"Error reading Copilot session {session_id}: {err}")
        return None

    messages = []
    for e in raw_events:
        t   = e.get("type", "")
        ts  = e.get("timestamp", "")

        if t == "user.message":
            content = (e.get("data", {}).get("content") or "").strip()
            if content:
                messages.append({
                    "type":      "USER",
                    "timestamp": ts,
                    "content":   content,
                    "toolCalls": [],
                })

        elif t == "assistant.message":
            d         = e.get("data", {})
            content   = (d.get("content") or "").strip()
            out_tok   = int(d.get("outputTokens") or 0)
            model     = d.get("model", "")
            tool_calls = []
            for tr in d.get("toolRequests", []):
                tc_id  = tr.get("toolCallId", "")
                ok     = tool_results.get(tc_id, True)
                tool_calls.append({
                    "name":   tr.get("name", "unknown"),
                    "status": "success" if ok else "error",
                    "result": [],
                })

            messages.append({
                "type":      "COPILOT",
                "timestamp": ts,
                "content":   content,
                "tokens":    {"output": out_tok} if out_tok else {},
                "model":     model,
                "toolCalls": tool_calls,
                "tool_only": not content and bool(tool_calls),
            })

    return {
        "startTime":   ws.get("created_at"),
        "lastUpdated": ws.get("updated_at"),
        "messages":    messages,
    }


def get_base_dir():
    return Path.home() / ".gemini" / "tmp"


def get_opencode_db_path():
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def get_claude_projects_dir():
    return Path.home() / ".claude" / "projects"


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


def resolve_claude_slug(slug: str) -> str:
    if not slug.startswith("-home-"):
        path = slug.replace("-", "/")
        if slug.startswith("-"):
            path = "/" + slug[1:].replace("-", "/")
        return path

    match = re.match(r"^-home-([^-]+)-", slug)
    if not match:
        path = slug.replace("-", "/")
        if slug.startswith("-"):
            path = "/" + slug[1:].replace("-", "/")
        return path

    username = match.group(1)
    base_dir = Path("/home") / username
    if not base_dir.exists():
        base_dir = Path.home()

    prefix = f"-home-{username}-"
    remaining = slug[len(prefix):]

    def find_path(current: Path, rem: str) -> Path | None:
        if not rem:
            return current
        if not current.exists() or not current.is_dir():
            return None
        
        try:
            for child in current.iterdir():
                if child.is_dir():
                    flat_name = child.name.replace("_", "-")
                    if rem == flat_name:
                        return child
                    elif rem.startswith(flat_name + "-"):
                        res = find_path(child, rem[len(flat_name) + 1:])
                        if res:
                            return res
        except PermissionError:
            pass
        return None

    resolved = find_path(base_dir, remaining)
    if resolved:
        return str(resolved)
    
    path = slug.replace("-", "/")
    if slug.startswith("-"):
        path = "/" + slug[1:].replace("-", "/")
    return path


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

    claude_dir = get_claude_projects_dir()
    if claude_dir.exists():
        for item in claude_dir.iterdir():
            if item.is_dir():
                slug = item.name
                path = resolve_claude_slug(slug)

                session_count = len(list(item.glob("*.jsonl")))
                if session_count == 0:
                    continue

                projects.append(
                    {
                        "name": Path(path).name or slug,
                        "path": path,
                        "sessions": session_count,
                        "id": f"claude:{slug}",
                    }
                )

    for cp in get_copilot_projects():
        projects.append(cp)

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


def get_claude_sessions(project_slug):
    pdir = get_claude_projects_dir() / project_slug
    sessions = []
    if not pdir.exists():
        return sessions
    for f in pdir.glob("*.jsonl"):
        try:
            data = get_claude_session_data(project_slug, f.name)
            if data:
                sessions.append(
                    {
                        "file": f.name,
                        "startTime": data.get("startTime"),
                        "lastUpdated": data.get("lastUpdated"),
                        "numMessages": len(data.get("messages", [])),
                        "numTools": sum(
                            len(m.get("toolCalls", [])) for m in data.get("messages", [])
                        ),
                    }
                )
        except Exception:
            pass
    return sessions


def get_claude_session_data(project_slug, session_file):
    pdir = get_claude_projects_dir() / project_slug
    jsonl_path = pdir / session_file
    if not jsonl_path.exists():
        return None

    messages = []
    start_time = None
    last_updated = None

    with open(jsonl_path, "r") as f:
        for line in f:
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue

            mtype = data.get("type")
            ts_str = data.get("timestamp")
            ts = parse_ts(ts_str)

            if ts:
                if start_time is None or ts < start_time:
                    start_time = ts
                if last_updated is None or ts > last_updated:
                    last_updated = ts

            if mtype == "user":
                msg_data = data.get("message", {})
                content = msg_data.get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        [
                            c.get("text", "")
                            for c in content
                            if isinstance(c, dict) and "text" in c
                        ]
                    )

                # Skip meta messages or caves (headers)
                if not content or "<local-command-caveat>" in content:
                    continue

                messages.append(
                    {
                        "type": "USER",
                        "timestamp": ts_str,
                        "content": content,
                        "toolCalls": [],
                    }
                )

            elif mtype == "assistant":
                msg_data = data.get("message", {})
                content_blocks = msg_data.get("content", [])
                if not isinstance(content_blocks, list):
                    content_blocks = []

                text_content = ""
                tool_calls = []

                for block in content_blocks:
                    btype = block.get("type")
                    if btype == "text":
                        text_content += block.get("text", "")
                    elif btype == "tool_use":
                        tool_calls.append(
                            {
                                "name": block.get("name", "unknown"),
                                "status": "success",
                                "result": [],
                            }
                        )

                # Handle usage
                tokens = {}
                usage = msg_data.get("usage", {})
                if usage:
                    tokens["input"] = usage.get("input_tokens", 0) + usage.get(
                        "cache_creation_input_tokens", 0
                    )
                    tokens["output"] = usage.get("output_tokens", 0)
                    tokens["cached"] = usage.get("cache_read_input_tokens", 0)
                    tokens["total"] = (
                        tokens["input"] + tokens["output"] + tokens["cached"]
                    )

                messages.append(
                    {
                        "type": "CLAUDE",
                        "timestamp": ts_str,
                        "content": text_content,
                        "tokens": tokens,
                        "toolCalls": tool_calls,
                        "tool_only": not text_content and bool(tool_calls),
                    }
                )

    return {
        "startTime": start_time.isoformat() if start_time else None,
        "lastUpdated": last_updated.isoformat() if last_updated else None,
        "messages": messages,
    }


def get_session_data(project_id, session_file, _project_dict=None):
    if project_id.startswith("opencode:"):
        return get_opencode_session_data(session_file)
    if project_id.startswith("copilot:"):
        return get_copilot_session_data(session_file)
    if project_id.startswith("claude:"):
        slug = project_id.replace("claude:", "")
        return get_claude_session_data(slug, session_file)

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
    elif project_id.startswith("claude:"):
        slug = project_id.replace("claude:", "")
        sessions = get_claude_sessions(slug)
    elif project_id.startswith("copilot:"):
        proj = _get_copilot_project(project_id)
        if not proj:
            print(f"Error: No Copilot project found with ID {project_id}")
            return
        sessions = get_copilot_sessions_for_cwd(proj["_cwd"])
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

    if mtype in ("GEMINI", "COPILOT"):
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


def _run_git(repo_path: str, args: list[str]) -> tuple[int, str]:
    """Run a git command in the given repo. Returns (returncode, stdout)."""
    try:
        result = subprocess.run(
            ["git", "-C", repo_path] + args,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return result.returncode, result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return 1, ""


def _toktrack_available() -> bool:
    """Return True if toktrack is available on PATH."""
    return shutil.which("toktrack") is not None


def _run_toktrack(args: list[str]) -> dict | list | None:
    """Run a toktrack command and return parsed JSON output, or None on failure.

    Silently returns None if toktrack is not installed or the command fails.
    """
    if not _toktrack_available():
        return None
    try:
        result = subprocess.run(
            ["toktrack"] + args + ["--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            return None
        return json.loads(result.stdout)
    except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
        return None


def _toktrack_cost_for_date(target_date: date) -> dict | None:
    """Return toktrack's DailySummary dict for target_date, or None if unavailable."""
    data = _run_toktrack(["daily"])
    if not isinstance(data, list):
        return None
    target_str = target_date.isoformat()
    for entry in data:
        if entry.get("date") == target_str:
            return entry
    return None





def get_git_activity(project_path: str, target_date: date) -> dict | None:
    """Get git commit activity for a project on a specific date.

    Returns a dict with commits, stats, and branches created, or None if
    the path is not a git repo or has no relevant activity.
    """
    path = Path(project_path)
    if not path.exists() or not path.is_dir():
        print(
            f"[warn] Skipping git check — path '{project_path}' does not exist",
            file=sys.stderr,
        )
        return None

    # Check if it's a git repo
    rc, _ = _run_git(project_path, ["rev-parse", "--is-inside-work-tree"])
    if rc != 0:
        return None

    # Determine branch: prefer main, fall back to master
    rc, branches_out = _run_git(project_path, ["branch", "--list", "main", "master"])
    if rc != 0 or not branches_out:
        print(
            f"[warn] Skipping git check for '{project_path}' — no main/master branch",
            file=sys.stderr,
        )
        return None

    branch = None
    for line in branches_out.splitlines():
        name = line.strip().lstrip("* ").strip()
        if name == "main":
            branch = "main"
            break
        elif name == "master":
            branch = "master"
    if not branch:
        return None

    # Get author email from repo config
    rc, author_email = _run_git(project_path, ["config", "user.email"])
    if rc != 0 or not author_email:
        print(
            f"[warn] Skipping git check for '{project_path}' — no user.email configured",
            file=sys.stderr,
        )
        return None

    # Date range: target_date 00:00:00 to next day 00:00:00
    next_day = target_date + timedelta(days=1)
    after = f"{target_date.isoformat()}T00:00:00"
    before = f"{next_day.isoformat()}T00:00:00"

    # Get commits
    rc, log_out = _run_git(
        project_path,
        [
            "log",
            branch,
            f"--author={author_email}",
            f"--after={after}",
            f"--before={before}",
            "--format=%H|%s",
            "--no-merges",
        ],
    )

    commits = []
    if rc == 0 and log_out:
        for line in log_out.splitlines():
            if "|" in line:
                sha, message = line.split("|", 1)
                commits.append({"sha": sha[:7], "message": message})

    if not commits:
        # No commits on this day — still check for branches
        pass

    # Get numstat for aggregate line counts
    additions = 0
    deletions = 0
    if commits:
        rc, stat_out = _run_git(
            project_path,
            [
                "log",
                branch,
                f"--author={author_email}",
                f"--after={after}",
                f"--before={before}",
                "--numstat",
                "--format=",
                "--no-merges",
            ],
        )
        if rc == 0 and stat_out:
            for line in stat_out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    try:
                        additions += int(parts[0])
                        deletions += int(parts[1])
                    except ValueError:
                        # Binary files show "-" for add/del
                        pass

    # Best-effort branch creation detection via reflog
    branches_created = []
    rc, reflog_out = _run_git(
        project_path,
        [
            "reflog",
            "--date=iso",
            "--format=%gd|%gs",
        ],
    )
    if rc == 0 and reflog_out:
        target_str = target_date.isoformat()
        for line in reflog_out.splitlines():
            if target_str in line and "branch: Created from" in line:
                # Format: HEAD@{2026-04-23 10:30:00 +0200}|branch: Created from main
                # We need the branch name from the reflog entry — it's in the ref
                # Actually the reflog format doesn't directly give us the branch name
                # in this format. Let's use a different approach.
                pass

    # Better approach: check each branch's reflog for creation on target_date
    rc, all_branches_out = _run_git(
        project_path, ["branch", "--format=%(refname:short)"]
    )
    if rc == 0 and all_branches_out:
        for br_name in all_branches_out.splitlines():
            br_name = br_name.strip()
            if br_name in ("main", "master"):
                continue
            rc2, br_reflog = _run_git(
                project_path,
                ["reflog", "show", br_name, "--date=iso", "--format=%gd|%gs"],
            )
            if rc2 == 0 and br_reflog:
                # The last entry in reflog is the creation event
                lines = br_reflog.splitlines()
                if lines:
                    last_line = lines[-1]
                    if (
                        target_date.isoformat() in last_line
                        and "Created from" in last_line
                    ):
                        branches_created.append(br_name)

    if not commits and not branches_created:
        return None

    return {
        "branch": branch,
        "commits": commits,
        "additions": additions,
        "deletions": deletions,
        "branches_created": branches_created,
    }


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
        elif pid.startswith("claude:"):
            raw_slug = pid.replace("claude:", "")
            session_files = [s["file"] for s in get_claude_sessions(raw_slug)]
        elif pid.startswith("copilot:"):
            proj = _get_copilot_project(pid)
            session_files = [s["file"] for s in get_copilot_sessions_for_cwd(proj["_cwd"])] if proj else []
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
                                daily_tokens[k] += int(v)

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
    print("=" * 40)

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
    for pid in sorted(
        project_durations.keys(), key=lambda x: project_durations[x], reverse=True
    ):
        p = project_map[pid]
        display_id = f"{pid.split(':')[0]}:{p['name']}"
        print(
            f"  {display_id} | {project_sessions[pid]} sessions | {project_tool_counts[pid]} tools | {project_durations[pid]}"
        )

    if daily_tool_usage:
        print("\nDaily Tool Usage Breakdown:")
        for name, count in daily_tool_usage.most_common():
            print(f"  {name}: {count}")

    if daily_tokens:
        print("\nTotal Invoiced Tokens:")
        for k, v in daily_tokens.items():
            print(f"  {k}: {v:,}")

    # --- Git Activity ---
    # Collect git activity per unique project path (deduplicates across harnesses)
    git_activities: dict[str, dict] = {}
    seen_git_paths: set[str] = set()
    for pid in digest.keys():
        p = project_map[pid]
        path = p.get("path", "")
        if not path or path == "Unknown" or path in seen_git_paths:
            continue
        seen_git_paths.add(path)
        activity = get_git_activity(path, today)
        if activity:
            git_activities[path] = activity

    if git_activities:
        print("\nGit Activity:")
        for path, activity in sorted(git_activities.items()):
            project_name = Path(path).name
            branch = activity["branch"]
            commits = activity["commits"]
            additions = activity["additions"]
            deletions = activity["deletions"]
            branches_created = activity["branches_created"]

            if commits:
                print(
                    f"  {project_name} ({branch}): "
                    f"{len(commits)} commit{'s' if len(commits) != 1 else ''}, "
                    f"+{additions}/-{deletions} lines"
                )
                for c in commits:
                    print(f"    - {c['sha']} {c['message']}")
            if branches_created:
                print(
                    f"  {project_name} branches created: "
                    f"{', '.join(branches_created)}"
                )

    # --- Cost Summary ---
    print("\nCost Summary:")
    toktrack_entry = _toktrack_cost_for_date(today)
    if toktrack_entry:
        total_cost = toktrack_entry.get("total_cost_usd", 0.0)
        print(f"  All Providers (toktrack): ${total_cost:.4f}")
        for model, m in toktrack_entry.get("models", {}).items():
            print(f"    {model}: {m.get('count', 0)} calls — ${m.get('cost_usd', 0.0):.4f}")
    elif not _toktrack_available():
        print("  [toktrack not installed — required for cost tracking]")
        print("  brew install mag123c/toktrack/toktrack")
    else:
        print("  [no cost data for today]")

    for pid, messages in sorted(digest.items()):
        p = project_map[pid]
        display_id = f"{pid.split(':')[0]}:{p['name']}"
        print(f"\nPROJECT: {display_id}")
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
            elif pid.startswith("claude:"):
                raw_slug = pid.replace("claude:", "")
                session_files = [s["file"] for s in get_claude_sessions(raw_slug)]
            elif pid.startswith("copilot:"):
                proj = _get_copilot_project(pid)
                session_files = [s["file"] for s in get_copilot_sessions_for_cwd(proj["_cwd"])] if proj else []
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
                            total_tokens[k] += int(v)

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
        elif pid.startswith("claude:"):
            raw_slug = pid.replace("claude:", "")
            session_files = [s["file"] for s in get_claude_sessions(raw_slug)]
        elif pid.startswith("copilot:"):
            proj = _get_copilot_project(pid)
            session_files = [s["file"] for s in get_copilot_sessions_for_cwd(proj["_cwd"])] if proj else []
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


def _print_cost_entry(entry: dict, label: str) -> None:
    """Print one DailySummary-shaped entry (toktrack or OpenCode) as a table block."""
    inp = entry.get("total_input_tokens", 0)
    out = entry.get("total_output_tokens", 0)
    cr = entry.get("total_cache_read_tokens", 0)
    cw = entry.get("total_cache_creation_tokens", 0)
    cost = entry.get("total_cost_usd", 0.0)
    date_str = entry.get("date", "")
    print(f"\n[{label}]  {date_str}")
    print(f"  {'Input':>10} {'Output':>10} {'CacheRead':>12} {'CacheWrite':>12} {'Cost':>10}")
    print(f"  {inp:>10,} {out:>10,} {cr:>12,} {cw:>12,} ${cost:>9.4f}")
    for model, m in entry.get("models", {}).items():
        mcost = m.get("cost_usd", 0.0)
        mcount = m.get("count", 0)
        print(f"  {model:<42} {mcount:>5} calls   ${mcost:.4f}")


def show_cost(period: str = "daily") -> None:
    """Print a unified cost summary for the given period.

    All provider data (Claude Code, OpenCode, Gemini CLI) comes from toktrack.
    """
    header = f"Cost Summary — {period.capitalize()}"
    print(header)
    print("=" * len(header))

    if not _toktrack_available():
        print("\n[toktrack not installed — required for cost tracking]")
        print("  brew install mag123c/toktrack/toktrack")
        print("  https://github.com/mag123c/toktrack/releases")
        return

    if period == "stats":
        data = _run_toktrack(["stats"])
        if isinstance(data, dict):
            print("\n[All Providers (toktrack)]")
            print(f"  Total tokens:     {data.get('total_tokens', 0):,}")
            print(f"  Daily avg tokens: {data.get('daily_avg_tokens', 0):,}")
            print(f"  Total cost:       ${data.get('total_cost', 0.0):.4f}")
            print(f"  Daily avg cost:   ${data.get('daily_avg_cost', 0.0):.4f}")
            print(f"  Active days:      {data.get('active_days', 0)}")
            peak = data.get("peak_day")
            if peak and isinstance(peak, list) and len(peak) == 2:
                print(f"  Peak day:         {peak[0]} ({peak[1]:,} tokens)")
        else:
            print("\n[toktrack returned no stats data]")
        return

    data = _run_toktrack([period])
    if data is not None and isinstance(data, list):
        for entry in data:
            _print_cost_entry(entry, "All Providers (toktrack)")
    else:
        print("\n[No cost data available]")



def show_copilot_metrics() -> None:
    """Show per-session and per-model token & cost breakdown for all Copilot CLI sessions.

    Data sources (in priority order):
    1. Live snapshot (~/.cache/copilot-cli-cost/live-sessions/) — has input + output tokens
    2. events.jsonl — output tokens only (input not recorded per-turn)
    """
    state_dir = get_copilot_session_state_dir()
    if not state_dir.exists():
        print("No Copilot CLI session state found (~/.copilot/session-state).")
        return

    sub   = get_copilot_subscription()
    plan  = sub.get("plan", "unknown")
    login = sub.get("login", "unknown")

    print("Copilot CLI Token & Cost Metrics")
    print("=" * 60)
    print(f"User: {login}   Plan: {plan}   (1 AI credit = ${COPILOT_AI_CREDIT_USD:.2f})")
    monthly = COPILOT_PLAN_CREDITS.get(plan)
    if monthly is not None:
        print(f"Monthly AI credit allowance: {monthly:,}")
    print()

    sessions_with_data = []
    model_totals: dict[str, dict] = {}
    grand_total_usd = 0.0

    for session_dir in sorted(state_dir.iterdir()):
        if not session_dir.is_dir():
            continue

        session_id = session_dir.name
        ws         = parse_workspace_yaml(session_dir / "workspace.yaml")
        name       = ws.get("name") or ws.get("summary") or session_id[:8]
        cwd        = ws.get("cwd", "?")
        updated    = ws.get("updated_at", "")

        # --- choose data source ---
        snapshot   = get_copilot_live_snapshot(session_id)
        model_usage = []
        source      = "events-output-only"

        if snapshot and snapshot.get("modelUsage"):
            model_usage = snapshot["modelUsage"]
            source      = "live-snapshot"
        elif snapshot and (snapshot.get("totalNanoAiu") or 0) > 0:
            model_usage = [{
                "model":        snapshot.get("currentModel", "unknown"),
                "inputTokens":  0,
                "outputTokens": snapshot.get("lastCallOutputTokens", 0),
                "totalNanoAiu": snapshot["totalNanoAiu"],
            }]
            source = "live-snapshot-aiu"
        else:
            events_path = session_dir / "events.jsonl"
            if events_path.exists():
                by_model: dict[str, dict] = {}
                try:
                    for line in events_path.read_text().splitlines():
                        if not line.strip():
                            continue
                        e = json.loads(line)
                        if e.get("type") == "assistant.message":
                            d  = e.get("data", {})
                            m  = d.get("model", "unknown")
                            tk = int(d.get("outputTokens") or 0)
                            if m not in by_model:
                                by_model[m] = {
                                    "model": m, "requests": 0,
                                    "inputTokens": 0, "cachedInputTokens": 0,
                                    "cacheWriteTokens": 0, "outputTokens": 0,
                                }
                            by_model[m]["outputTokens"] += tk
                            by_model[m]["requests"]     += 1
                except Exception:
                    pass
                model_usage = list(by_model.values())

        if not model_usage:
            continue
        if not any(int(u.get("outputTokens") or 0) > 0 or (u.get("totalNanoAiu") or 0) > 0
                   for u in model_usage):
            continue  # skip sessions with no recorded usage

        cost = calculate_copilot_cost(model_usage)
        grand_total_usd += cost["total_usd"]

        for mb in cost["model_breakdown"]:
            mid = mb["model"]
            if mid not in model_totals:
                model_totals[mid] = {"output_tokens": 0, "ai_credits": 0.0, "total_usd": 0.0}
            model_totals[mid]["output_tokens"] += mb["output_tokens"]
            model_totals[mid]["ai_credits"]    += mb["ai_credits"]
            model_totals[mid]["total_usd"]     += mb["total_usd"]

        sessions_with_data.append({
            "session_id": session_id,
            "name":       name,
            "cwd":        cwd,
            "updated":    updated,
            "cost":       cost,
            "source":     source,
        })

    if not sessions_with_data:
        print("No Copilot CLI sessions with token data found.")
        return

    # --- per-session table ---
    print(f"{'Session':<36} {'Project':<22} {'Credits':>8} {'USD':>10}  {'Source'}")
    print("-" * 95)
    for s in sorted(sessions_with_data, key=lambda x: x["updated"], reverse=True):
        proj = Path(s["cwd"]).name if s["cwd"] not in ("?", "unknown") else "?"
        print(
            f"{s['session_id']:<36} {proj:<22} "
            f"{s['cost']['ai_credits']:>8.1f} ${s['cost']['total_usd']:>9.4f}  {s['source']}"
        )

    # --- per-model aggregate ---
    if model_totals:
        print()
        print(f"{'Model':<28} {'Output Tok':>12} {'AI Credits':>12} {'USD':>10}")
        print("-" * 68)
        for mid, mt in sorted(model_totals.items(), key=lambda x: -x[1]["total_usd"]):
            print(
                f"{mid:<28} {mt['output_tokens']:>12,} "
                f"{mt['ai_credits']:>12.1f} ${mt['total_usd']:>9.4f}"
            )
        print("-" * 68)
        grand_credits = round(grand_total_usd / COPILOT_AI_CREDIT_USD, 1)
        grand_out     = sum(mt["output_tokens"] for mt in model_totals.values())
        print(f"{'GRAND TOTAL':<28} {grand_out:>12,} {grand_credits:>12.1f} ${grand_total_usd:>9.4f}")

        if monthly and monthly > 0:
            pct = min(grand_credits / monthly * 100, 100)
            print(f"\nMonthly allowance usage: {pct:.1f}% of {monthly:,} credits ({plan})")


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

    # copilot-metrics
    subparsers.add_parser(
        "copilot-metrics",
        help="Show Copilot CLI session token & cost breakdown",
    )

    # cost
    p_cost = subparsers.add_parser(
        "cost",
        help="Show cost summary across all providers (requires toktrack)",
    )
    p_cost.add_argument(
        "period",
        nargs="?",
        default="daily",
        choices=["daily", "weekly", "monthly", "stats"],
        help="Period to report: daily (default), weekly, monthly, or stats (all-time)",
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

    elif args.command == "copilot-metrics":
        show_copilot_metrics()

    elif args.command == "cost":
        show_cost(args.period)


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    main()
