# workbench-env (07 §1): the office environment's image plus the three server users,
# the lockdown script (spike S4, R7-12) and the review app (04), Phase 2.
#
#   wbtools   filesystem, pdf, docs, sheets   writes the claim's working/
#   wbmail    mail                            owns /.apps_data/mail
#   wbassess  assessment (and --admin)        owns /.apps_data/assessmentApp, writes deliverables/
#
# The gateway, populate and the coordinator stay root. lockdown.sh runs as a
# post-populate hook and sets the world's owners and modes; run/servers.py
# starts each server through setpriv. Build with build.sh beside this file,
# which passes workbench/assessment as the `assessment` build context.
ARG BASE=office-environment:local
FROM ${BASE}

RUN for u in wbtools:2101 wbmail:2102 wbassess:2103; do \
      name="${u%%:*}"; id="${u##*:}"; \
      groupadd --gid "$id" "$name" \
      && useradd --uid "$id" --gid "$id" --create-home --shell /usr/sbin/nologin "$name"; \
    done

COPY lockdown.sh /app/workbench/lockdown.sh
RUN chmod 0755 /app/workbench/lockdown.sh

# The review app, in its own venv like the office environment's servers
# (uv sync --locked).
# Its lock names the office environment's shared MCP library by the repo path
# ../../office-environment/mcp_servers/mail/packages/mcp-shared; here that path
# is the base image's own copy, so the app runs the library the image's servers
# run (R9-3). Installed non-editable, so `assessment --fingerprint` hashes the
# installed sources, which the manifest pins (review_app.sha256).
COPY --from=assessment pyproject.toml uv.lock /app/workbench/assessment/
COPY --from=assessment src/ /app/workbench/assessment/src/
# The taxonomy, its own package since R11-4: the app's lock names it as ../taxonomy.
COPY --from=taxonomy pyproject.toml /app/workbench/taxonomy/
COPY --from=taxonomy src/ /app/workbench/taxonomy/src/
RUN --mount=type=cache,target=/root/.cache/uv \
    mkdir -p /app/office-environment \
 && ln -s /app/mcp_servers /app/office-environment/mcp_servers \
 && cd /app/workbench/assessment \
 && uv sync --locked --no-dev --no-editable --python /usr/bin/python3.13 \
 && rm -rf /app/workbench/assessment/src /app/workbench/taxonomy \
 && /app/workbench/assessment/.venv/bin/assessment --fingerprint

# Same check as the base image (the gateway's /health), restated so this image doesn't depend
# on what the base sets.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-8080}/health" > /dev/null || exit 1
