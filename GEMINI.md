# llm_log_digest

## Project Overview
`llm_log_digest` is a CLI tool for parsing, browsing, and analysing the history of LLM coding-agent sessions. It supports two providers:

| Provider | Storage location |
|---|---|
| **Gemini CLI** | `~/.gemini/tmp/<project>/chats/*.json` |
| **OpenCode** | `~/.local/share/opencode/opencode.db` (SQLite) |

**Main Technologies:**
- **Python:** 3.10+ (uses `X | Y` union-type syntax)
- **Dependency Management:** [uv](https://github.com/astral-sh/uv)

## Building and Running
This project uses `uv` for execution. All subcommands follow the pattern:

```bash
uv run main.py <subcommand> [options]
```

### Subcommands

- **List all projects:**
  ```bash
  uv run main.py list-projects
  uv run main.py list-projects --additional-folders ~/projects ~/work
  ```

- **List sessions for a project:**
  ```bash
  uv run main.py list-sessions <project_id>
  ```

- **Show a full conversation:**
  ```bash
  uv run main.py show-session <project_id> <session_file>
  uv run main.py show-session <project_id> <session_file> --show-tools
  ```

- **Show token and tool-usage statistics:**
  ```bash
  uv run main.py stats
  uv run main.py stats --project <project_id>
  uv run main.py stats --project <project_id> --session <session_file>
  ```

- **Full-text search across session history:**
  ```bash
  uv run main.py search "your query"
  uv run main.py search "your query" --project <project_id>
  ```

- **Generate a daily digest:**
  ```bash
  uv run main.py daily-digest
  uv run main.py daily-digest 2026-02-25
  ```

- **OpenCode token and cost metrics:**
  ```bash
  uv run main.py opencode-metrics
  ```

### Project ID format

The `<project_id>` token is shown in the `Project ID` column of `list-projects`:

| Provider | Format | Example |
|---|---|---|
| Gemini | `gemini:<dir-name>` | `gemini:my-project` |
| OpenCode | `opencode:<hex-id>` | `opencode:01abc123...` |

## Development Conventions
- **Code Style:** Follow standard Python PEP 8 conventions.
- **No third-party dependencies:** The tool uses only the Python standard library (`argparse`, `sqlite3`, `re`, `json`, `pathlib`, `hashlib`, `collections`, `datetime`).
- **Testing:**
  - [TODO] Implement unit tests.
