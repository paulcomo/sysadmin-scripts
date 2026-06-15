#!/usr/bin/env bash
set -euo pipefail

###############################################################################
# Archive Drop Zone Sync
#
# Watches a user-facing drop zone, copies completed project folders to a
# nearline/archive target with rsync, then moves the originals to a staging
# folder for the next archival step.
#
# This is written for a sysadmin-run shared storage workflow:
#   - operators/users place completed project folders in a drop zone
#   - this script prevents multiple runs with a lock file
#   - it temporarily makes the drop zone read-only while rsync is active
#   - it retries transient rsync failures
#   - it logs the run and can notify email/Slack-compatible webhooks
#
# All site-specific values are configurable by environment variables so the
# script can be published safely and adapted without editing code.
###############################################################################

# Required paths. Set these in a wrapper, cron file, launchd unit, or shell.
DROP_ZONE="${DROP_ZONE:-/srv/archive/drop-zone}"
STAGING_DIR="${STAGING_DIR:-/srv/archive/staging}"
ARCHIVE_DEST="${ARCHIVE_DEST:-/mnt/nearline/archive}"
PROJECTS_DIR="${PROJECTS_DIR:-/srv/projects}"

# Runtime files and logging.
LOCKFILE="${LOCKFILE:-/tmp/archive-dropzone-sync.lock}"
LOG_DIR="${LOG_DIR:-/var/log/archive-dropzone-sync}"
LOG_RETENTION_DAYS="${LOG_RETENTION_DAYS:-180}"
TIMESTAMP="$(date '+%Y_%m_%d_%H_%M')"
LOG_FILE="${LOG_DIR}/archive-dropzone-sync_${TIMESTAMP}.log"

# Notifications are optional. Leave blank to disable.
NOTIFY_SUCCESS="${NOTIFY_SUCCESS:-}"
NOTIFY_ERROR="${NOTIFY_ERROR:-}"
WEBHOOK_URL="${WEBHOOK_URL:-}"

# Drop zone permissions after a successful run. Only the drop-zone root is
# changed; contents are not recursively chmodded.
DROPZONE_RESET_PERMS="${DROPZONE_RESET_PERMS:-770}"

DRY_RUN=false

usage() {
  echo "Usage: $0 [-d]"
  echo "  -d  Dry run. Show actions without changing files."
}

json_escape() {
  # Minimal JSON string escaping for webhook text payloads.
  sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e ':a;N;$!ba;s/\r//g;s/\n/\\n/g'
}

send_webhook() {
  # Sends a simple Slack-compatible {"text":"..."} payload if WEBHOOK_URL is set.
  local message="$1"
  local escaped payload

  [[ -n "${WEBHOOK_URL}" ]] || return 0

  escaped="$(printf '%s' "$message" | json_escape)"
  payload="{\"text\":\"${escaped}\"}"

  curl -sS --retry 3 --retry-delay 5 -m 15 \
    -X POST -H 'Content-type: application/json' \
    --data "${payload}" \
    "${WEBHOOK_URL}" >/dev/null 2>&1 || echo "WARNING: webhook notification failed"
}

send_mail_if_configured() {
  # Sends an email when a recipient is configured and a local mail command exists.
  local recipient="$1"
  local subject="$2"
  local body_file="$3"

  [[ -n "${recipient}" ]] || return 0
  command -v mail >/dev/null 2>&1 || {
    echo "WARNING: mail command not found; skipping email to ${recipient}"
    return 0
  }

  mail -s "${subject}" "${recipient}" < "${body_file}" >/dev/null 2>&1 || true
}

while getopts ":dh" opt; do
  case "${opt}" in
    d) DRY_RUN=true ;;
    h) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
done

# This script changes shared-storage permissions, so it should run with the
# account that owns the workflow, often root.
if [[ $(id -u) -ne 0 && "${ALLOW_NON_ROOT:-false}" != "true" ]]; then
  echo "Please run as root, or set ALLOW_NON_ROOT=true for testing."
  exit 1
fi

if [[ -e "${LOCKFILE}" ]]; then
  echo "Script already running: ${LOCKFILE}"
  exit 1
fi

mkdir -p "$(dirname "${LOCKFILE}")" "${LOG_DIR}"
find "${LOG_DIR}" -name "archive-dropzone-sync_*.log" -type f \
  -mtime +"${LOG_RETENTION_DAYS}" -delete 2>/dev/null || true

touch "${LOG_FILE}"
chmod 644 "${LOG_FILE}"
exec > >(tee "${LOG_FILE}") 2>&1

touch "${LOCKFILE}"
ORIG_PERMS=""

cleanup() {
  # Always remove the lock file. If the drop zone was locked down, attempt to
  # restore its original mode even when rsync or a later step fails.
  local rc=$?
  if [[ -n "${ORIG_PERMS}" && "${DRY_RUN}" == false ]]; then
    echo "Cleanup: restoring ${DROP_ZONE} permissions to ${ORIG_PERMS}"
    chmod "${ORIG_PERMS}" "${DROP_ZONE}" 2>/dev/null || true
  fi
  rm -f "${LOCKFILE}" 2>/dev/null || true
  exit "${rc}"
}
trap cleanup EXIT

echo "=== Archive drop-zone sync started at $(date) ==="
[[ "${DRY_RUN}" == true ]] && echo "*** DRY RUN MODE ***"

# Fail early if the storage layout is not mounted or configured correctly.
for required_dir in "${DROP_ZONE}" "${STAGING_DIR}" "${ARCHIVE_DEST}" "${PROJECTS_DIR}"; do
  if [[ ! -d "${required_dir}" ]]; then
    echo "ERROR: required directory missing: ${required_dir}"
    exit 1
  fi
done

# The staging area should be empty before moving new jobs into it. This prevents
# mixing two archival batches together.
staging_count="$(find "${STAGING_DIR}" -mindepth 1 -maxdepth 2 -type d | wc -l | tr -d ' ')"
if [[ "${staging_count}" -ne 0 ]]; then
  echo "ERROR: staging directory is not empty: ${STAGING_DIR}"
  exit 1
fi

drop_count="$(find "${DROP_ZONE}" -mindepth 1 -maxdepth 2 -type d | wc -l | tr -d ' ')"
if [[ "${drop_count}" -eq 0 ]]; then
  echo "No project folders found in drop zone. Exiting."
  exit 0
fi

# Optional convenience step: if a folder in the drop zone starts with the same
# project/job number as a canonical folder in PROJECTS_DIR, rename it to match
# the canonical project folder name.
for folder in "${DROP_ZONE}"/*; do
  [[ -d "${folder}" ]] || continue
  folder_name="$(basename "${folder}")"

  mapfile -t matches < <(
    find "${PROJECTS_DIR}" -maxdepth 1 -type d \
      \( -name "${folder_name:0:2}*" -o -name "${folder_name:0:3}*" \) \
      -print
  )

  if (( ${#matches[@]} == 1 )); then
    correct_name="$(basename "${matches[0]}")"
    if [[ "${folder_name}" != "${correct_name}" ]]; then
      if [[ "${DRY_RUN}" == true ]]; then
        echo "Dry run: mv '${folder}' '${DROP_ZONE}/${correct_name}'"
      else
        mv -- "${folder}" "${DROP_ZONE}/${correct_name}"
        echo "Renamed ${folder_name} -> ${correct_name}"
      fi
    fi
  elif (( ${#matches[@]} > 1 )); then
    echo "WARNING: multiple canonical matches for ${folder_name}; skipping rename"
  else
    echo "WARNING: no canonical match for ${folder_name}; keeping original name"
  fi
done

ORIG_PERMS="$(stat -c '%a' "${DROP_ZONE}")"
echo "Original ${DROP_ZONE} permissions: ${ORIG_PERMS}"

if [[ "${DRY_RUN}" == false ]]; then
  echo "Making drop zone read-only during rsync"
  chmod 555 "${DROP_ZONE}"
fi

rsync_cmd=("rsync" "-avE" "--progress" "--exclude=.*" "${DROP_ZONE}/" "${ARCHIVE_DEST}/")
rsync_exit=0

if [[ "${DRY_RUN}" == true ]]; then
  echo "Dry run: ${rsync_cmd[*]}"
else
  rsync_exit=1
  for attempt in {1..5}; do
    echo "rsync attempt ${attempt}/5"
    if "${rsync_cmd[@]}"; then
      rsync_exit=0
      break
    fi
    rsync_exit=$?
    echo "Attempt ${attempt} failed with exit ${rsync_exit}; retrying in 15 seconds"
    sleep 15
  done
fi

if [[ "${DRY_RUN}" == false ]]; then
  echo "Restoring original drop-zone permissions"
  chmod "${ORIG_PERMS}" "${DROP_ZONE}"
  ORIG_PERMS=""
fi

if [[ "${rsync_exit}" -ne 0 && "${DRY_RUN}" == false ]]; then
  echo "ERROR: rsync failed with exit ${rsync_exit}"
  send_mail_if_configured "${NOTIFY_ERROR}" "Archive sync failed - exit ${rsync_exit}" "${LOG_FILE}"
  send_webhook ":x: Archive sync failed. rsync exit ${rsync_exit}. Log: ${LOG_FILE}"
  exit 1
fi

size_copied="$(du -sh "${DROP_ZONE}" 2>/dev/null | awk '{print $1}')"
echo "rsync completed successfully; ${size_copied} copied"
send_mail_if_configured "${NOTIFY_SUCCESS}" "Archive sync success - ${size_copied} copied" "${LOG_FILE}"

if [[ "${DRY_RUN}" == true ]]; then
  echo "Dry run: would move drop-zone contents to ${STAGING_DIR}"
else
  shopt -s nullglob
  items=("${DROP_ZONE}"/*)
  shopt -u nullglob

  if (( ${#items[@]} > 0 )); then
    mv -- "${items[@]}" "${STAGING_DIR}/"
    echo "Moved ${#items[@]} top-level item(s) to staging"
  else
    echo "WARNING: no items found to move after rsync"
  fi
fi

if [[ "${DRY_RUN}" == false ]]; then
  staged_summary="$(
    find "${STAGING_DIR}" -mindepth 1 -maxdepth 2 -type d -print0 |
      xargs -0 -r du -chs |
      awk '$2 != "total" { size=$1; path=$2; sub(".*/","",path); print size "\t" path }'
  )"

  if [[ -n "${staged_summary}" ]]; then
    printf '%s\n' "${staged_summary}"
    webhook_jobs="$(printf '%s\n' "${staged_summary}" | awk '{printf "- %s (%s)\\n", $2, $1}')"
    send_webhook ":white_check_mark: Archive sync complete - ${size_copied} copied.\n\nStaged folders:\n${webhook_jobs}"
  else
    send_webhook ":white_check_mark: Archive sync complete - ${size_copied} copied. No staged-folder summary was produced."
  fi
fi

if [[ "${DRY_RUN}" == false ]]; then
  chmod "${DROPZONE_RESET_PERMS}" "${DROP_ZONE}" || true
else
  echo "Dry run: would chmod ${DROPZONE_RESET_PERMS} ${DROP_ZONE}"
fi

echo "=== Archive drop-zone sync completed at $(date) ==="
