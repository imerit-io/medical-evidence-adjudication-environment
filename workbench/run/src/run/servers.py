"""The gateway's servers and the tools the agent must see (05 §2, 07 §3 step 4).

`servers: officeenv1` registers the office environment's five servers (Phase 1,
R8-1); `servers: full` adds the review app, `assessment` (04, Phase 2): 63 tools.
Each starts through `setpriv` as its user (03 §6, R7-12), in individual-tool mode,
keyed as 05 §2 names it, so the model sees `<key>_<tool>` (R7-11). The office
environment's entries are spike S4's, unchanged; the review app's is S4's with the
real package.
"""

SETPRIV = [
    "--init-groups",
    "--no-new-privs",
    "--inh-caps=-all",
    "--bounding-set=-all",
    "--",
]

# key: (user, package folder under /app/mcp_servers, server folder, root env)
_SERVERS = {
    "filesystem": ("wbtools", "filesystem", "filesystem_server",
                   {"APP_FS_ROOT": "/filesystem", "SERVER_NAME": "filesystem"}),
    "pdf": ("wbtools", "pdfs", "pdf_server", {"APP_PDF_ROOT": "/filesystem"}),
    "docs": ("wbtools", "documents", "docs_server", {"APP_DOCS_ROOT": "/filesystem"}),
    "sheets": ("wbtools", "spreadsheets", "sheets_server", {"APP_SHEETS_ROOT": "/filesystem"}),
    "mail": ("wbmail", "mail", "mail_server", {"APP_MAIL_DATA_ROOT": "/.apps_data/mail"}),
}

# 05 §2.1-2.4, bare names.
TOOLS = {
    "filesystem": ["list_files", "read_image_file", "read_text_file", "search_files",
                   "get_file_metadata", "get_directory_tree"],
    "pdf": ["create_pdf", "read_pdf_pages", "read_image", "read_page_as_image", "search_pdf"],
    "docs": ["create_document", "delete_document", "get_document_overview",
             "read_document_content", "read_image", "add_content_text", "edit_content_text",
             "delete_content_text", "add_image", "modify_image", "apply_formatting",
             "header_footer", "page_margins", "page_orientation", "comments"],
    "sheets": ["create_spreadsheet", "delete_spreadsheet", "read_tab", "read_csv",
               "list_tabs_in_spreadsheet", "add_tab", "delete_tab", "edit_spreadsheet",
               "add_content_text", "delete_content_cell", "create_chart", "filter_tab"],
    "mail": ["list_mails", "read_mail", "search_mail", "send_mail", "reply_mail",
             "reply_all_mail", "forward_mail"],
    # 05 §2.5, 04 §5.1: the agent's 18. The admin tools (04 §9) are never on the gateway.
    "assessment": ["get_taxonomy", "list_index", "list_tags", "get_summary",
                   "add_index_entries", "update_index_entry", "delete_index_entry",
                   "create_tags", "update_tag", "delete_tag", "create_conflict_note",
                   "create_red_flag_note", "link_bill", "unlink_bill", "add_summary_entry",
                   "edit_summary_entry", "delete_summary_entry", "render_summary"],
}
ADMIN_TOOLS = ["record_submission", "deliver_documents"]
OFFICEENV1 = ["filesystem", "pdf", "docs", "sheets", "mail"]

MAIL_SERVER_DIR = "/app/mcp_servers/mail/mcp_servers/mail_server"
MAIL_PYTHON = "/app/mcp_servers/mail/.venv/bin/python"
MAIL_ENV = {"HOME": "/home/wbmail", "MCP_TRANSPORT": "stdio", "USE_INDIVIDUAL_TOOLS": "true",
            "APP_MAIL_DATA_ROOT": "/.apps_data/mail"}

# The review app (docker/env/Dockerfile): the same command for the gateway's
# process and, with --admin, the coordinator's (04 §1, 07 §3 step 5).
ASSESS_DIR = "/app/workbench/assessment"
ASSESS_CMD = f"{ASSESS_DIR}/.venv/bin/assessment"
ASSESS_ENV = {"HOME": "/home/wbassess", "MCP_TRANSPORT": "stdio",
              "USE_INDIVIDUAL_TOOLS": "true", "APP_FS_ROOT": "/filesystem",
              "APP_ASSESSMENT_ROOT": "/.apps_data/assessmentApp"}


def server_entry(key: str) -> dict:
    if key == "assessment":
        return {"transport": "stdio", "command": "/usr/bin/setpriv",
                "args": ["--reuid=wbassess", "--regid=wbassess", *SETPRIV, ASSESS_CMD],
                "cwd": ASSESS_DIR, "env": dict(ASSESS_ENV)}
    user, package, server, root_env = _SERVERS[key]
    return {
        "transport": "stdio",
        "command": "/usr/bin/setpriv",
        "args": [f"--reuid={user}", f"--regid={user}", *SETPRIV,
                 f"/app/mcp_servers/{package}/.venv/bin/python", "main.py"],
        "cwd": f"/app/mcp_servers/{package}/mcp_servers/{server}",
        "env": {"HOME": f"/home/{user}", "MCP_TRANSPORT": "stdio",
                "USE_INDIVIDUAL_TOOLS": "true", **root_env},
    }


def keys(servers: str) -> list[str]:
    if servers == "officeenv1":
        return OFFICEENV1
    if servers == "full":
        return [*OFFICEENV1, "assessment"]
    raise ValueError(f"servers: {servers!r} is neither officeenv1 nor full")


def mcp_config(servers: str) -> dict:
    """The `/apps` body for a manifest's `servers` setting."""
    return {"mcpServers": {key: server_entry(key) for key in keys(servers)}}


def expected_tools(servers: str) -> set[str]:
    return {f"{key}_{tool}" for key in keys(servers) for tool in TOOLS[key]}


def compare_tools(live: list[str], servers: str) -> list[str]:
    """Differences between the live tool list and 05 §2: names and count (I14)."""
    expected = expected_tools(servers)
    problems = []
    if len(live) != len(set(live)):
        problems.append(f"duplicate tool names: {sorted({t for t in live if live.count(t) > 1})}")
    if missing := sorted(expected - set(live)):
        problems.append(f"missing: {', '.join(missing)}")
    if extra := sorted(set(live) - expected):
        problems.append(f"not in 05 §2: {', '.join(extra)}")
    if len(live) != len(expected):
        problems.append(f"{len(live)} tools, expected {len(expected)}")
    return problems
