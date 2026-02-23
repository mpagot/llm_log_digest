# llm-log-digest

## Project Overview
`llm-log-digest` is a Python tool designed to analyze and summarize log files using Large Language Models (LLMs). The project is currently in its initial setup phase.

**Main Technologies:**
- **Python:** 3.13+
- **Dependency Management:** [uv](https://github.com/astral-sh/uv)

## Building and Running
This project uses `uv` for development and execution.

- **List all projects:**
  ```bash
  uv run main.py --list-projects
  ```
- **List sessions for a specific project:**
  ```bash
  uv run main.py --project <project_id>
  ```
- **Show details for a specific session (with tool calls):**
  ```bash
  uv run main.py --project <project_id> --session <session_filename.json> --show-tools
  ```
- **Show statistics (global, per-project, or per-session):**
  ```bash
  uv run main.py --stats
  uv run main.py --project <project_id> --stats
  ```
- **Search history for a keyword:**
  ```bash
  uv run main.py --search "your query"
  ```
- **Generate a daily digest (for today's work):**
  ```bash
  uv run main.py --daily-digest
  ```

## Development Conventions
- **Code Style:** Follow standard Python PEP 8 conventions.
- **Logging:** Use lazy formatting (`logger.info("message %s", value)`) instead of f-strings for log messages.
- **System Path:** Do not use `sys.path.insert`.
- **Testing:** 
  - [TODO] Implement unit tests.
  - When implemented, tests should not use `caplog` to inspect log output.
