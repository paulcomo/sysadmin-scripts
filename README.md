# Sysadmin Scripts

Small operational scripts for shared-storage, endpoint, and production-support
workflows. These examples are sanitized: paths, recipients, webhook URLs, and
organization-specific values are configured with flags or environment variables.

## Scripts

- `archive-dropzone-sync.sh` - rsync-based drop-zone to archive workflow with locking, retries, logging, staging, and optional notifications.
- `stale-projects-report.py` - HTML report of stale project folders grouped by top-level folder/client.
- `tiff-contact-sheet.py` - threaded TIFF thumbnail generation and static HTML contact sheet output.
- `mac-hardware-benchmark-ranker.py` - enriches a Mac inventory CSV with Geekbench data for refresh planning.
- `multiping.py` - terminal monitor for continuously pinging multiple hosts.

## Notes

These are sysadmin tools, not a framework. The intent is to show practical
automation patterns: make paths configurable, fail early, keep logs, support
dry-run where changes are risky, and make reports useful to non-technical teams.
