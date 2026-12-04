# Filesystem MCP Server

Filesystem MCP server

## Tools

### Structured output

`list_files`, `read_text_file`, `search_files`, `get_file_metadata` and
`get_directory_tree` declare a typed `outputSchema` and return matching
`structuredContent` alongside their text. The text content block is exactly the
text the tool has always returned; the structured payload carries the same
facts, built from the same values. Failures these tools *return* (for example
`[not found: /path]`) come back with an `error` field holding the same message,
so the payload validates on every path. Optional fields are omitted rather than
sent as `null`. `read_image_file` returns image content and has no output
schema. See `utils/structured_output.py`.

### 1. `list_files`

List files and folders in the given path.

---

### 2. `read_image_file`

Read an image file from the filesystem.

---

### 3. `read_text_file`

Read the contents of a text file. Only files with a supported extension are readable
(see the `file_path` field description for the full list).

#### File size limits

There is **no general server-side size cap**. `read_text_file` reads whatever the file
contains, so the effective ceiling is the memory available to the container. Files
larger than 3&nbsp;GB (`LARGE_FILE_WARNING_BYTES`) are still read, but the server logs
a slow / high-memory warning. The one exception is `.eml` (MIME email), which is
capped at 25 MB (`EML_MAX_BYTES`) because parsing decodes the whole message —
including its base64 parts — in memory.

Callers cap a read with `max_size`, a byte count enforced against the file on disk
before any content is read:

| `max_size` | Behavior |
|------------|----------|
| `0` (default) | No `max_size` limit. The file is read whatever its size (the 25 MB `.eml` cap still applies). |
| positive, file ≤ `max_size` | The file is read in full. The bound is inclusive. |
| positive, file > `max_size` | `ValueError: File too large: <actual> bytes exceeds max_size of <max_size> bytes`. No content is returned — the read is never silently truncated. |
| negative | `ValueError: max_size must be >= 0 (0 means no limit), got <value>` |
| non-integer | `ValueError: max_size must be an integer number of bytes` |

`max_size` counts bytes on disk, not decoded characters, so a multi-byte UTF-8 file
can exceed a limit that its character count would satisfy.

---
