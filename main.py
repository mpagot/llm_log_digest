import os
import json
import argparse
import re
from pathlib import Path
from datetime import datetime, date, timedelta
from collections import Counter, defaultdict

def get_base_dir():
    return Path.home() / ".gemini" / "tmp"

def get_history_summary():
    base_dir = get_base_dir()
    projects = []

    if not base_dir.exists():
        return None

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
                    "id": item.name
                })
    return projects

def get_session_data(project_id, session_file):
    session_path = get_base_dir() / project_id / "chats" / session_file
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
    mtype = msg.get("type", "unknown").upper()
    content = format_content(msg.get("content", ""))
    
    if mtype == "USER" and "displayContent" in msg:
        disp = msg["displayContent"]
        if isinstance(disp, list):
            content = "\n".join([b.get("text", "") for b in disp if isinstance(b, dict)])
    return content

def list_sessions(project_id):
    project_dir = get_base_dir() / project_id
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

    print(f"{'Session File':<40} {'Messages':<10} {'Started':<25} {'Last Updated'}")
    print("-" * 110)
    for s in sorted(sessions, key=lambda x: x['startTime'], reverse=True):
        print(f"{s['file']:<40} {s['numMessages']:<10} {s['startTime']:<25} {s['lastUpdated']}")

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

def generate_daily_digest():
    base_dir = get_base_dir()
    today = date.today()
    today_str = today.isoformat()
    projects = get_history_summary()
    
    digest = defaultdict(list)
    daily_tokens = Counter()
    daily_errors = 0
    project_durations = defaultdict(timedelta)
    project_sessions = Counter()
    project_tool_counts = Counter()
    all_timestamps = []
    daily_tool_usage = Counter()
    
    for p in projects:
        pdir = base_dir / p['id'] / "chats"
        if not pdir.exists(): continue
        
        for f in pdir.glob("*.json"):
            data = get_session_data(p['id'], f.name)
            if not data: continue
            
            ts_today = []
            session_tool_count = 0
            for msg in data.get("messages", []):
                ts = parse_ts(msg.get("timestamp"))
                if ts and ts.date() == today:
                    ts_today.append(ts)
                    all_timestamps.append(ts)
                    digest[p['id']].append(msg)
                    if msg.get("type") == "gemini":
                        tokens = msg.get("tokens", {})
                        for k, v in tokens.items():
                            daily_tokens[k] += v
                        for tool in msg.get("toolCalls", []):
                            name = tool.get("name", "unknown")
                            daily_tool_usage[name] += 1
                            session_tool_count += 1

                            if tool.get("status") != "success":
                                daily_errors += 1
                            for res in tool.get("result", []):
                                func_res = res.get("functionResponse", {})
                                if func_res.get("isError"):
                                    daily_errors += 1
            
            if ts_today:
                project_durations[p['id']] += (max(ts_today) - min(ts_today))
                project_sessions[p['id']] += 1
                project_tool_counts[p['id']] += session_tool_count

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
        print(f"{pid:<40} {project_sessions[pid]:<10} {project_tool_counts[pid]:<10} {project_durations[pid]}")

    print("\nDaily Tool Usage Breakdown:")
    for name, count in daily_tool_usage.most_common():
        print(f"  {name:<40}: {count}")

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
        print(f"\nPROJECT: {pid}")
        print("-" * 40)
        
        # Extract "Topics" (User Requests)
        user_requests = [get_clean_message_content(m).strip() for m in messages if m.get("type") == "user"]
        if user_requests:
            print("Topics discussed:")
            for req in user_requests:
                # Truncate and clean for the summary list
                summary = req.split('\n')[0][:80]
                print(f"  * {summary}...")
        
        print("\nFull Stream:")
        for msg in sorted(messages, key=lambda x: x.get("timestamp", "")):
            mtype = msg.get("type", "unknown").upper()
            if mtype in ["USER", "GEMINI"]:
                content = get_clean_message_content(msg)
                print(f"\n{mtype}: {content}")
        print("\n" + "="*80)

def parse_ts(ts_str):
    if not ts_str or ts_str == "Unknown":
        return None
    try:
        # Handle formats like 2026-02-23T19:15:23.123Z
        return datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
    except ValueError:
        return None

def show_stats(project_id=None, session_file=None):
    base_dir = get_base_dir()
    total_tokens = Counter()
    tool_counts = Counter()
    mcp_tool_counts = Counter()
    total_sessions = 0
    total_messages = 0
    total_duration = timedelta()
    error_count = 0

    target_projects = [project_id] if project_id else [p['id'] for p in get_history_summary()]

    for pid in target_projects:
        pdir = base_dir / pid / "chats"
        if not pdir.exists(): continue
        
        files = [session_file] if session_file else [f.name for f in pdir.glob("*.json")]
        for f in files:
            data = get_session_data(pid, f)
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
                if msg.get("type") == "gemini":
                    tokens = msg.get("tokens", {})
                    for k, v in tokens.items():
                        total_tokens[k] += v
                    
                    for tool in msg.get("toolCalls", []):
                        name = tool.get("name", "unknown")
                        if "_" in name:
                            mcp_tool_counts[name] += 1
                        else:
                            tool_counts[name] += 1
                        
                        # Check for errors
                        if tool.get("status") != "success":
                            error_count += 1
                        else:
                            # Check for shell command errors in results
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
    
    print("\nBuilt-in Tool Usage:")
    for k, v in tool_counts.most_common():
        print(f"  {k:<25}: {v}")

    if mcp_tool_counts:
        print("\nMCP Tool Usage:")
        for k, v in mcp_tool_counts.most_common():
            print(f"  {k:<25}: {v}")
    
    print("\nTool Usage:")
    for k, v in tool_counts.most_common():
        print(f"  {k:<25}: {v}")

def search_history(query, project_id=None):
    base_dir = get_base_dir()
    pattern = re.compile(query, re.IGNORECASE)
    results = []

    target_projects = [project_id] if project_id else [p['id'] for p in get_history_summary()]

    for pid in target_projects:
        pdir = base_dir / pid / "chats"
        if not pdir.exists(): continue
        
        for f in pdir.glob("*.json"):
            data = get_session_data(pid, f.name)
            if not data: continue
            
            for msg in data.get("messages", []):
                content = format_content(msg.get("content", ""))
                if pattern.search(content):
                    results.append({
                        "project": pid,
                        "session": f.name,
                        "timestamp": msg.get("timestamp"),
                        "type": msg.get("type"),
                        "content": content
                    })

    print(f"Search results for '{query}':")
    print("=" * 80)
    for r in results:
        print(f"[{r['timestamp']}] {r['project']} / {r['session']} ({r['type']})")
        snippet = r['content'].replace('\n', ' ')[:100]
        print(f"  > {snippet}...")
        print("-" * 40)
    print(f"Found {len(results)} matches.")

def main():
    parser = argparse.ArgumentParser(description="Gemini CLI History Parser")
    parser.add_argument("--list-projects", action="store_true", help="List all projects")
    parser.add_argument("--project", type=str, help="Project ID")
    parser.add_argument("--session", type=str, help="Session filename")
    parser.add_argument("--show-tools", action="store_true", help="Show tool calls in session details")
    parser.add_argument("--stats", action="store_true", help="Show statistics")
    parser.add_argument("--search", type=str, help="Search query")
    parser.add_argument("--daily-digest", action="store_true", help="Generate a digest of today's work")

    args = parser.parse_args()

    if args.daily_digest:
        generate_daily_digest()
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
            print(f"{p['id']:<40} {p['sessions']:<10} {p['path']}")
    elif args.project and not args.session:
        list_sessions(args.project)
    elif args.project and args.session:
        show_session(args.project, args.session, args.show_tools)

if __name__ == "__main__":
    main()
