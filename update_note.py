import re
from pathlib import Path

note_path = Path("/home/michelepa/Documents/obsidian_vaults/work_generic/work_generic/Captain's Log/2026-06-10.md")
digest_path = Path("/tmp/daily_digest_2026-06-10.md")

if not digest_path.exists():
    print(f"Error: {digest_path} does not exist.")
    exit(1)

note_content = note_path.read_text(encoding="utf-8")
digest_content = digest_path.read_text(encoding="utf-8")

# Let's check if "# Agents Activities Summary" exists in the note.
# We want to match H1 heading exactly.
pattern = re.compile(r"^#\s+Agents Activities Summary\b", re.MULTILINE)
match = pattern.search(note_content)

if match:
    print("Found existing Agents Activities Summary heading. Performing replace operation.")
    # The API replacement strategy: replace everything from "# Agents Activities Summary"
    # until the next H1 heading, or end of file.
    # Note: the heading target itself is preserved, and its body is replaced.
    # So we want to replace the content under the "# Agents Activities Summary" heading with everything from digest_content after the first "# Agents Activities Summary" line.
    
    # Let's extract the new body from digest_content
    digest_lines = digest_content.splitlines()
    body_lines = []
    found_heading = False
    for line in digest_lines:
        if line.strip().startswith("# Agents Activities Summary"):
            found_heading = True
            continue
        if found_heading:
            body_lines.append(line)
    new_body = "\n".join(body_lines).strip()
    
    # Let's find where the heading starts in the note, and where the next H1 starts
    heading_start_idx = match.start()
    # Next H1 starts after this heading
    next_h1_match = re.search(r"^#\s+(?!Agents Activities Summary\b)", note_content[heading_start_idx + len("# Agents Activities Summary"):], re.MULTILINE)
    
    if next_h1_match:
        next_h1_idx = heading_start_idx + len("# Agents Activities Summary") + next_h1_match.start()
        updated_note = note_content[:heading_start_idx] + "# Agents Activities Summary\n\n" + new_body + "\n\n" + note_content[next_h1_idx:]
    else:
        updated_note = note_content[:heading_start_idx] + "# Agents Activities Summary\n\n" + new_body + "\n"
else:
    print("Heading 'Agents Activities Summary' not found. Appending full report to the end of the note.")
    # Fallback to append at the end of the note
    # Make sure we have a blank line before appending
    if not note_content.endswith("\n\n"):
        if note_content.endswith("\n"):
            note_content += "\n"
        else:
            note_content += "\n\n"
    updated_note = note_content + digest_content + "\n"

note_path.write_text(updated_note, encoding="utf-8")
print("Successfully updated daily note!")
