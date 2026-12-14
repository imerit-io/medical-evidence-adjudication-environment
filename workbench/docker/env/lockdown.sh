#!/bin/sh
# Set the world's owners and modes after populate (03 §6, R6-15). Runs as root,
# as a post-populate hook on the last /data/populate call, before /apps.
#
#   lockdown.sh <claim_id> [full|officeenv1]
#
# Everything starts root-owned and read-only to the servers' users; then each
# writable place is handed to the one user that writes it (03 §5).
#
# officeenv1 (Phase 1, R8-2): there is no review app, so the agent writes its
# summary into deliverables/ itself, and deliverables/ goes to wbtools. Without
# it, deliverables/ is wbassess's, as 03 §6 says.
set -eu

claim="$1"
mode="${2:-full}"
fs=/filesystem
apps=/.apps_data
case_dir="$fs/claims/$claim"

[ -d "$case_dir" ] || { echo "lockdown: no claim folder $case_dir" >&2; exit 1; }
case "$mode" in full|officeenv1) ;; *) echo "lockdown: unknown mode $mode" >&2; exit 1;; esac
mkdir -p "$case_dir/working" "$case_dir/deliverables" \
         "$apps/mail" "$apps/assessmentApp/cases/$claim" "$apps/.coordinator"

# Read-only for everyone but root. Populate's shared-group contract (setgid,
# group-writable) is undone: a group bit would hand the tree to whoever is in it.
chown -R root:root "$fs" "$apps"
find "$fs" "$apps" -type d -exec chmod u=rwx,g=rx,o=rx,g-s {} +
find "$fs" "$apps" -type f -exec chmod u=rw,g=r,o=r {} +

# The agent's notes: the file tools' user.
chown -R wbtools:wbtools "$case_dir/working"
# The summary. Full: only the review app writes it. Phase 1: the agent, through
# docs. Everyone may read it (docs reads it back, mail attaches it).
if [ "$mode" = officeenv1 ]; then
  chown -R wbtools:wbtools "$case_dir/deliverables"
else
  chown -R wbassess:wbassess "$case_dir/deliverables"
fi
# Each app's own state, private to it.
chown -R wbmail:wbmail "$apps/mail"
chmod -R u=rwX,go= "$apps/mail"
chown -R wbassess:wbassess "$apps/assessmentApp"
chmod -R u=rwX,go= "$apps/assessmentApp"
# The coordinator's area: root only.
chmod -R u=rwX,go= "$apps/.coordinator"

echo "lockdown: $claim ($mode) done"
