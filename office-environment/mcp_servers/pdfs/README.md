# PDFs MCP Server

A Python-based framework for rapidly developing Model Context Protocol (MCP) servers


## Tools (Default Mode)

These are the individual tools available by default:

### Structured output

`create_pdf`, `read_pdf_pages` and `search_pdf` declare a typed `outputSchema`
and return matching `structuredContent` alongside their text. The text content
block is exactly the text the tool has always returned; the structured payload
carries the same facts, built from the same values (`CreatePdfResult`,
`ReadPdfPagesResult`, `SearchResult`). Failures these tools *return* as plain
text (for example `File not found: /a.pdf`) come back with an `error` field, so
the payload validates on every path. Optional fields are omitted rather than
sent as `null`. `read_image` and `read_page_as_image` return image content and
have no output schema. The consolidated `pdf` meta-tool is unchanged. See
`utils/structured_output.py`.

### 1. `create_pdf`

Create a new PDF document from structured content blocks.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `directory` | string | Yes | Directory path (must start with /) |
| `file_name` | string | Yes | PDF file name (must end with .pdf) |
| `content` | array[object] | Yes | Non-empty list of content blocks (paragraph, heading, table, etc.) |
| `metadata` | object | No | Optional PDF metadata (title, subject, author) |
| `page_size` | string | No | Page size: "letter" or "a4". Default: "letter" |

---

### 2. `read_pdf_pages`

Extract text, images, strikethrough annotations, and filled interactive form
(AcroForm) field values from PDF pages. Each page's filled fields are listed by
name under a `Form fields:` heading at the end of that page's text, and again as
a structured `form_fields` list.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `file_path` | string | Yes | Path to the PDF file (must start with /) |
| `pages` | array[integer] | No | List of page numbers to extract. Default: all pages |
| `password` | string | No | Password for a password-protected PDF. Omit for ordinary PDFs and PDFs that open with an empty password |

---

### 3. `read_image`

Read an embedded image from a PDF using its annotation key. Uncached
annotations are extracted from the document on demand, so no prior
`read_pdf_pages` call is required.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `file_path` | string | Yes | Path to the PDF file |
| `annotation` | string | Yes | Image annotation key in the format `page{N}_img{M}`, as listed in read_pdf_pages output |
| `password` | string | No | Password for a password-protected PDF. Omit for ordinary PDFs and PDFs that open with an empty password |

---

### 4. `read_page_as_image`

Render a PDF page as an image.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `file_path` | string | Yes | Path to the PDF file |
| `page_number` | integer | Yes | Page number to render |
| `password` | string | No | Password for a password-protected PDF. Omit for ordinary PDFs and PDFs that open with an empty password |

---

### 5. `search_pdf`

Search for text within a PDF document.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `file_path` | string | Yes | Path to the PDF file |
| `query` | string | Yes | Search query string |
| `case_sensitive` | boolean | No | Case-sensitive search. Default: false |
| `password` | string | No | Password for a password-protected PDF. Omit for ordinary PDFs and PDFs that open with an empty password |

Pages whose text cannot be extracted are named in the result (`error`, and a
`Warning:` line after any matches) instead of being counted as pages without a match.

---

## Consolidated Tools

When using consolidated mode, these meta-tools combine multiple operations:

### 1. `pdf`

PDF operations: create, read, search, and extract images from .pdf files.

**Parameters:**
| Name | Type | Default | Description |
|------|------|---------|-------------|
| `action` | enum['help', 'create', 'read_pages', 'read_image', 'page_as_image', 'search'] | Ellipsis | Action to perform |
| `file_path` | string? | null | Absolute path to PDF file. REQUIRED for read_pages, read_image, page_as_image, search. |
| `directory` | string? | null | Directory for 'create' action. Use '/' for root. REQUIRED for create. |
| `file_name` | string? | null | File name for 'create' action (e.g., 'report.pdf'). REQUIRED for create. |
| `content` | array[object[string, Any]]? | null | Non-empty content blocks for 'create': [{type, text, ...}] |
| `metadata` | object[string, Any]? | null | PDF metadata for 'create': {title?, author?, ...} |
| `page_size` | string? | null | Page size for 'create': 'letter' or 'a4' |
| `pages` | array[integer]? | null | Page numbers to read (1-indexed), None for all |
| `page_number` | integer? | null | Page number for 'page_as_image' (1-indexed) |
| `annotation` | string? | null | Image annotation key for 'read_image' |
| `query` | string? | null | Search text. Matches names, descriptions. Case-insensitive. |
| `case_sensitive` | boolean? | null | Case-sensitive search (default: False) |
| `whole_documents` | boolean? | null | Match whole words only (default: False) |
| `max_results` | integer? | null | Maximum results to return (default: 100) |
| `context_chars` | integer? | null | Context characters around match (default: 50) |
| `password` | string? | null | Password for a password-protected PDF (read_pages, read_image, page_as_image, search) |

---

### 2. `pdf_schema`

Get JSON schema for pdf input/output models.

**Parameters:**
| Name | Type | Default | Description |
|------|------|---------|-------------|
| `model` | string | Ellipsis | Model name: 'input', 'output', or a result type |

---
