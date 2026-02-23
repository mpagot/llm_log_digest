import os
import json
import argparse
import re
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
        return datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return None

def get_opencode_history_summary():
    db_path = get_opencode_db_path()
    if not db_path.exists():
        return []
    
    projects = []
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
            projects.append({
                "name": name,
                "path": worktree,
                "sessions": count,
                "id": f"opencode:{pid}"
            })
        conn.close()
    except Exception as e:
        print(f"Error reading OpenCode database: {e}")
    return projects

def get_history_summary():
    base_dir = get_base_dir()
    projects = []

    if base_dir.exists():
        for item in base_dir.iterdir():
            if item.is_dir():
                chats_dir = item / "chats"
                if chats_dir.exists():
                    project_root_file = item / ".project_root"
                    project_path = "Unknown"
                    if project_root_file.exists():
                        project_path = project_root_file.read_text().strip()
                    
                    num_sessions = len(list(chats_dir.glob("*.json")))
                    projects.append({
                        "name": item.name,
                        "path": project_path,
                        "sessions": num_sessions,
                        "id": f"gemini:{item.name}"
                    })
    
    projects.extend(get_opencode_history_summary())
    return projects

def get_opencode_sessions(project_id):
    db_path = get_opencode_db_path()
    sessions = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        cursor = conn.cursor()
        
        # Get base session info
        cursor.execute("""
            SELECT s.id, s.time_created, s.time_updated, COUNT(DISTINCT m.id)
            FROM session s
            LEFT JOIN message m ON s.id = m.session_id
            WHERE s.project_id = ?
            GROUP BY s.id
        """, (project_id,))
        
        base_sessions = cursor.fetchall()
        
        for sid, created, updated, msg_count in base_sessions:
            # Count native tool calls in messages
            cursor.execute("""
                SELECT SUM(json_array_length(json_extract(data, '$.tool_calls')))
                FROM message
                WHERE session_id = ? AND json_extract(data, '$.tool_calls') IS NOT NULL
            """, (sid,))
            native_tool_count = cursor.fetchone()[0] or 0
            
            # Count structured tool parts or synthetic tool calls
            cursor.execute("""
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
            """, (sid,))
            structured_tool_count = cursor.fetchone()[0] or 0
            
            # Use max to avoid double counting if both are present for same turns
            tool_count = max(native_tool_count, structured_tool_count)
            
            sessions.append({
                "file": sid,
                "startTime": created,
                "lastUpdated": updated,
                "numMessages": msg_count,
                "numTools": tool_count
            })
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
        cursor.execute("SELECT time_created, time_updated FROM session WHERE id = ?", (session_id,))
        meta = cursor.fetchone()
        if not meta: return None
        
        # Get messages
        cursor.execute("SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created", (session_id,))
        messages = []
        for mid, mdata_json in cursor.fetchall():
            mdata = json.loads(mdata_json)
            
            # Get parts (actual text)
            cursor.execute("SELECT data FROM part WHERE message_id = ? ORDER BY time_created", (mid,))
            part_data = [json.loads(p[0]) for p in cursor.fetchall()]
            
            # OpenCode part format is {"type": "text", "text": "..."}
            # We want to normalize this to something Gemini-like or at least consistent
            content = "\n".join([p.get("text", "") for p in part_data if p.get("type") == "text"])
            
            tool_calls = []
            
            # 1. Parse native tool_calls from message JSON (standard OpenAI format)
            if "tool_calls" in mdata:
                for tc in mdata["tool_calls"]:
                    func = tc.get("function", {})
                    tool_calls.append({
                        "name": func.get("name", "unknown"),
                        "status": "success",
                        "result": []
                    })

            # 2. Parse tool calls from structured parts (OpenCode native format)
            for p in part_data:
                ptype = p.get("type")
                if ptype == "tool":
                    tool_name = p.get("tool")
                    if tool_name:
                        # Avoid duplicates
                        if not any(tc["name"] == tool_name for tc in tool_calls):
                            tool_calls.append({
                                "name": tool_name,
                                "status": p.get("state", {}).get("status", "success"),
                                "result": []
                            })
                elif p.get("synthetic"):
                    # Fallback for synthetic text-based tool calls
                    text = p.get("text", "")
                    match = re.search(r"Called the (.*?) tool with the following input:", text)
                    if match:
                        tool_name = match.group(1).lower()
                        if not any(tc["name"] == tool_name for tc in tool_calls):
                            tool_calls.append({
                                "name": tool_name,
                                "status": "success",
                                "result": []
                            })

            messages.append({
                "type": mdata.get("role", "unknown"),
                "timestamp": mdata.get("time", {}).get("created"),
                "content": content,
                "tokens": mdata.get("tokens", {}),
                "toolCalls": tool_calls
            })
        
        conn.close()
        return {
            "startTime": meta[0],
            "lastUpdated": meta[1],
            "messages": messages
        }
    except Exception as e:
        print(f"Error reading OpenCode session data: {e}")
        return None

def get_session_data(project_id, session_file):
    if project_id.startswith("opencode:"):
        return get_opencode_session_data(session_file)
    
    # Remove gemini: prefix for internal path construction
    pid = project_id.replace("gemini:", "")
    session_path = get_base_dir() / pid / "chats" / session_file
    if not session_path.exists():
        return None
    with open(session_path, 'r') as f:
        return json.load(f)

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
            content = "\n".join([b.get("text", "") for b in disp if isinstance(b, dict)])
    return content

def list_sessions(project_id):
    if project_id.startswith("opencode:"):
        pid = project_id.replace("opencode:", "")
        sessions = get_opencode_sessions(pid)
    else:
        pid = project_id.replace("gemini:", "")
        project_dir = get_base_dir() / pid
        chats_dir = project_dir / "chats"
        
        if not chats_dir.exists():
            print(f"Error: No sessions found for project {project_id}")
            return

        sessions = []
        for f in chats_dir.glob("*.json"):
            try:
                with open(f, 'r') as j:
                    data = json.load(j)
                    sessions.append({
                        "file": f.name,
                        "startTime": data.get("startTime", "Unknown"),
                        "lastUpdated": data.get("lastUpdated", "Unknown"),
                        "numMessages": len(data.get("messages", []))
                    })
            except Exception as e:
                print(f"Error reading {f}: {e}")

    print(f"{'Session File':<40} {'Messages':<10} {'Tools':<10} {'Started':<25} {'Last Updated'}")
    print("-" * 120)
    for s in sorted(sessions, key=lambda x: (str(parse_ts(x['startTime'])) if parse_ts(x['startTime']) else ""), reverse=True):
        started = parse_ts(s['startTime'])
        updated = parse_ts(s['lastUpdated'])
        num_tools = s.get('numTools', 0)
        print(f"{s['file']:<40} {s['numMessages']:<10} {num_tools:<10} {str(started) if started else 'Unknown':<25} {str(updated) if updated else 'Unknown'}")

def show_session(project_id, session_file, show_tools=False):
    data = get_session_data(project_id, session_file)
    if not data:
        print(f"Error: Session file {session_file} not found.")
        return

    print(f"Project: {project_id}")
    print(f"Session: {session_file}")
    print("=" * 100)

    for msg in data.get("messages", []):
        mtype = msg.get("type", "unknown").upper()
        content = get_clean_message_content(msg)
        timestamp = msg.get("timestamp", "")
        print(f"\n[{timestamp}] {mtype}:")
        print("-" * 20)
        print(content)
        
        if mtype == "GEMINI":
            if "thoughts" in msg:
                print("\n  Thoughts:")
                for thought in msg["thoughts"]:
                    print(f"  * {thought.get('subject')}: {thought.get('description')}")
            
            if show_tools and "toolCalls" in msg:
                print("\n  Tool Calls:")
                for tool in msg["toolCalls"]:
                    name = tool.get("name")
                    status = tool.get("status")
                    print(f"  > Tool: {name} (Status: {status})")

def generate_daily_digest(target_date=None):
    today = target_date or date.today()
    today_str = today.isoformat()
    projects = get_history_summary()
    project_map = {p['id']: p for p in projects}
    
    digest = defaultdict(list)
    daily_tokens = Counter()
    daily_errors = 0
    project_durations = defaultdict(timedelta)
    project_sessions = Counter()
    project_tool_counts = Counter()
    all_timestamps = []
    daily_tool_usage = Counter()
    
    for p in projects:
        pid = p['id']
        session_files = []
        
        if pid.startswith("opencode:"):
            raw_pid = pid.replace("opencode:", "")
            session_files = [s['file'] for s in get_opencode_sessions(raw_pid)]
        else:
            raw_pid = pid.replace("gemini:", "")
            pdir = get_base_dir() / raw_pid / "chats"
            if pdir.exists():
                session_files = [f.name for f in pdir.glob("*.json")]
        
        for sf in session_files:
            data = get_session_data(pid, sf)
            if not data: continue
            
            ts_today = []
            session_tool_count = 0
            for msg in data.get("messages", []):
                ts = parse_ts(msg.get("timestamp"))
                if ts and ts.date() == today:
                    ts_today.append(ts)
                    all_timestamps.append(ts)
                    digest[pid].append(msg)
                    
                    tokens = msg.get("tokens", {})
                    if tokens:
                        for k, v in tokens.items():
                            if isinstance(v, (int, float)):
                                daily_tokens[k] += v
                    
                    for tool in msg.get("toolCalls", []):
                        provider = pid.split(':')[0]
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
                project_durations[pid] += (max(ts_today) - min(ts_today))
                project_sessions[pid] += 1
                project_tool_counts[pid] += session_tool_count

    if not digest:
        print(f"No activity found for today ({today_str}).")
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
    for pid in sorted(project_durations.keys(), key=lambda x: project_durations[x], reverse=True):
        p = project_map[pid]
        display_id = f"{pid.split(':')[0]}:{p['name']}"
        print(f"{display_id:<40} {project_sessions[pid]:<10} {project_tool_counts[pid]:<10} {project_durations[pid]}")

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
            "total": "Grand Total"
        }
        for k, v in daily_tokens.items():
            label = token_labels.get(k, k.capitalize())
            print(f"  {label:<20}: {v:,}")
    
    for pid, messages in sorted(digest.items()):
        p = project_map[pid]
        display_id = f"{pid.split(':')[0]}:{p['name']}"
        print(f"\nPROJECT: {display_id}")
        print("-" * 40)
        
        # Extract "Topics" (User Requests)
        user_requests = [get_clean_message_content(m).strip() for m in messages if m.get("type").lower() == "user"]
        if user_requests:
            print("Topics discussed:")
            for req in user_requests:
                summary = req.split('\n')[0][:80]
                print(f"  * {summary}...")
        
        print("\nFull Stream:")
        for msg in sorted(messages, key=lambda x: str(parse_ts(x.get("timestamp")))):
            mrole = msg.get("type", "unknown").upper()
            if mrole in ["USER", "GEMINI", "ASSISTANT"]:
                content = get_clean_message_content(msg)
                print(f"\n{mrole}: {content}")
        print("\n" + "="*80)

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
        target_projects = [p for p in get_history_summary() if p['id'] == project_id]
    else:
        target_projects = get_history_summary()

    for p in target_projects:
        pid = p['id']
        session_files = []
        
        if session_file:
            session_files = [session_file]
        else:
            if pid.startswith("opencode:"):
                raw_pid = pid.replace("opencode:", "")
                session_files = [s['file'] for s in get_opencode_sessions(raw_pid)]
            else:
                raw_pid = pid.replace("gemini:", "")
                pdir = get_base_dir() / raw_pid / "chats"
                if pdir.exists():
                    session_files = [f.name for f in pdir.glob("*.json")]
        
        for sf in session_files:
            data = get_session_data(pid, sf)
            if not data: continue
            
            total_sessions += 1
            messages = data.get("messages", [])
            total_messages += len(messages)

            # Duration
            start = parse_ts(data.get("startTime"))
            end = parse_ts(data.get("lastUpdated"))
            if start and end:
                total_duration += (end - start)
            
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
                            elif "response" in func_res and isinstance(func_res["response"], dict):
                                if func_res["response"].get("exit_code") and func_res["response"].get("exit_code") != 0:
                                    error_count += 1

    print(f"Statistics for {'Session ' + session_file if session_file else ('Project ' + project_id if project_id else 'All Projects')}")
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
            "total": "Grand Total"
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

def search_history(query, project_id=None):
    pattern = re.compile(query, re.IGNORECASE)
    results = []

    target_projects = []
    if project_id:
        target_projects = [p for p in get_history_summary() if p['id'] == project_id]
    else:
        target_projects = get_history_summary()

    for p in target_projects:
        pid = p['id']
        session_files = []
        
        if pid.startswith("opencode:"):
            raw_pid = pid.replace("opencode:", "")
            session_files = [s['file'] for s in get_opencode_sessions(raw_pid)]
        else:
            raw_pid = pid.replace("gemini:", "")
            pdir = get_base_dir() / raw_pid / "chats"
            if pdir.exists():
                session_files = [f.name for f in pdir.glob("*.json")]
        
        for sf in session_files:
            data = get_session_data(pid, sf)
            if not data: continue
            
            for msg in data.get("messages", []):
                content = get_clean_message_content(msg)
                if pattern.search(content):
                    results.append({
                        "project": pid,
                        "session": sf,
                        "timestamp": msg.get("timestamp"),
                        "type": msg.get("type"),
                        "content": content
                    })

    print(f"Search results for '{query}':")
    print("=" * 80)
    for r in results:
        ts = parse_ts(r['timestamp'])
        print(f"[{ts if ts else r['timestamp']}] {r['project']} / {r['session']} ({r['type']})")
        snippet = r['content'].replace('\n', ' ')[:100]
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
        print(f"{'GRAND TOTAL':<30} {'':<10} {'':<10} {grand_total_tokens:<10} ${grand_total_cost:.4f}")
        
        conn.close()
    except Exception as e:
        print(f"Error reading metrics from OpenCode: {e}")

def main():
    parser = argparse.ArgumentParser(description="LLM History & Metrics Parser (Gemini & OpenCode)")
    parser.add_argument("--list-projects", action="store_true", help="List all projects")
    parser.add_argument("--project", type=str, help="Project ID")
    parser.add_argument("--session", type=str, help="Session filename/ID")
    parser.add_argument("--show-tools", action="store_true", help="Show tool calls in session details")
    parser.add_argument("--stats", action="store_true", help="Show statistics")
    parser.add_argument("--search", type=str, help="Search query")
    parser.add_argument("--daily-digest", nargs='?', const='today', help="Generate a digest of today's work or a specific date (YYYY-MM-DD)")
    parser.add_argument("--opencode-metrics", action="store_true", help="Show detailed OpenCode metrics")

    args = parser.parse_args()

    if args.daily_digest:
        target_date = date.today()
        if args.daily_digest != 'today':
            try:
                target_date = date.fromisoformat(args.daily_digest)
            except ValueError:
                print(f"Error: Invalid date format '{args.daily_digest}'. Use YYYY-MM-DD.")
                return
        generate_daily_digest(target_date)
    elif args.opencode_metrics:
        show_opencode_metrics()
    elif args.search:
        search_history(args.search, args.project)
    elif args.stats:
        show_stats(args.project, args.session)
    elif args.list_projects or (not args.project and not args.session):
        projects = get_history_summary()
        if not projects:
            print("No project history found.")
            return
        print(f"{'Project ID':<40} {'Sessions':<10} {'Path'}")
        print("-" * 100)
        for p in sorted(projects, key=lambda x: x['sessions'], reverse=True):
            display_id = f"{p['id'].split(':')[0]}:{p['name']}"
            print(f"{display_id:<40} {p['sessions']:<10} {p['path']}")
    elif args.project and not args.session:
        list_sessions(args.project)
    elif args.project and args.session:
        show_session(args.project, args.session, args.show_tools)

if __name__ == "__main__":
    main()
