#!/usr/bin/env python3
"""
Stale project folder report.

Scans a shared projects directory, finds job/project folders that have not had
real work files modified recently, totals their size, and generates an HTML
report. The report can be written to disk and optionally emailed through a local
SMTP relay.

This is useful for storage cleanup conversations: instead of saying "the share
is full," you can send a concrete list of stale, large folders grouped by
client/team so producers can confirm what's safe to archive.
"""

from __future__ import annotations

import argparse
import os
import smtplib
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path
from typing import Optional


IGNORED_FILENAMES = {".DS_Store", "Thumbs.db"}
IGNORED_PREFIXES = ("._",)


def is_numeric_job(name: str) -> bool:
    """Treat folders starting with a digit as job/project folders."""
    return bool(name) and name[0].isdigit()


def is_real_work_file(filename: str) -> bool:
    """Ignore common metadata files that should not reset the project age."""
    if filename in IGNORED_FILENAMES:
        return False
    return not filename.startswith(IGNORED_PREFIXES)


def directory_size_gib(path: Path) -> float:
    """Use du for a filesystem-accurate folder size in GiB."""
    result = subprocess.run(["du", "-sb", str(path)], capture_output=True, text=True, check=True)
    size_bytes = int(result.stdout.split()[0])
    return size_bytes / (1024**3)


def newest_work_mtime_epoch(root: Path) -> Optional[float]:
    """Return the newest mtime for non-noise files under a project folder."""
    newest: Optional[float] = None

    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            if not is_real_work_file(filename):
                continue

            full_path = Path(dirpath) / filename
            try:
                mtime = full_path.stat().st_mtime
            except OSError:
                continue

            if newest is None or mtime > newest:
                newest = mtime

    return newest


def gib_to_tib(gib: float) -> float:
    return gib / 1024.0


def build_report_html(
    subject: str,
    old_days: int,
    max_rows_per_group: int,
    grouped_jobs: dict[str, list[dict[str, object]]],
    group_totals_gib: dict[str, float],
    total_count: int,
    total_gib: float,
) -> str:
    """Render a simple email-friendly HTML report."""
    html = f"""
    <html>
    <head>
      <style>
        body {{ font-family: Arial, sans-serif; }}
        table {{ border-collapse: collapse; width: 100%; font-family: monospace; }}
        th, td {{ border: 1px solid #ddd; padding: 6px; text-align: left; }}
        th {{ background-color: #f2f2f2; }}
      </style>
    </head>
    <body>
      <h2>{escape(subject)}</h2>
      <p>Folders with no qualifying file changes in the last {old_days} days.</p>
      <p>
        <strong>Total Stale Jobs:</strong> {total_count}<br>
        <strong>Total Size:</strong> {gib_to_tib(total_gib):.2f} TiB
      </p>
    """

    for group in sorted(grouped_jobs.keys()):
        jobs = sorted(grouped_jobs[group], key=lambda item: float(item["size_gib"]), reverse=True)
        html += f"""
        <h3>{escape(group)} - Jobs: {len(jobs)}, {gib_to_tib(group_totals_gib[group]):.2f} TiB</h3>
        <table>
          <tr>
            <th>Project Folder</th>
            <th>Size (GiB)</th>
            <th>Last Work Date</th>
          </tr>
        """

        for job in jobs[:max_rows_per_group]:
            html += f"""
            <tr>
              <td>{escape(str(job['job']))}</td>
              <td>{float(job['size_gib']):.2f}</td>
              <td>{escape(str(job['last_work']))}</td>
            </tr>
            """

        html += "</table>"

    html += "</body></html>"
    return html


def send_email(smtp_host: str, sender: str, recipients: list[str], subject: str, html: str) -> None:
    """Send the generated report through a local or configured SMTP server."""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP(smtp_host) as server:
        server.sendmail(sender, recipients, msg.as_string())


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an stale project folder report.")
    parser.add_argument("--base-path", default=os.environ.get("PROJECTS_BASE_PATH", "/srv/projects"))
    parser.add_argument("--old-days", type=int, default=int(os.environ.get("OLD_DAYS", "240")))
    parser.add_argument("--max-rows-per-group", type=int, default=50)
    parser.add_argument("--output", default="stale-projects-report.html")
    parser.add_argument("--email-to", default=os.environ.get("REPORT_EMAIL_TO", ""))
    parser.add_argument("--email-from", default=os.environ.get("REPORT_EMAIL_FROM", "reports@example.com"))
    parser.add_argument("--smtp-host", default=os.environ.get("SMTP_HOST", "localhost"))
    args = parser.parse_args()

    base_path = Path(args.base_path)
    if not base_path.is_dir():
        raise SystemExit(f"Base path does not exist or is not a directory: {base_path}")

    cutoff_epoch = (datetime.now() - timedelta(days=args.old_days)).timestamp()
    grouped_jobs: dict[str, list[dict[str, object]]] = defaultdict(list)
    group_totals_gib: dict[str, float] = defaultdict(float)
    total_gib = 0.0
    total_count = 0

    # Expected layout is base/group/job-folder, such as projects/client/12345_name.
    for group_folder in sorted(base_path.iterdir()):
        if not group_folder.is_dir():
            continue

        for job_folder in sorted(group_folder.iterdir()):
            if not job_folder.is_dir() or not is_numeric_job(job_folder.name):
                continue

            newest_epoch = newest_work_mtime_epoch(job_folder)
            if newest_epoch is None or newest_epoch > cutoff_epoch:
                continue

            size_gib = directory_size_gib(job_folder)
            if size_gib <= 0:
                continue

            grouped_jobs[group_folder.name].append(
                {
                    "job": job_folder.name,
                    "size_gib": size_gib,
                    "last_work": datetime.fromtimestamp(newest_epoch).strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
            group_totals_gib[group_folder.name] += size_gib
            total_gib += size_gib
            total_count += 1

    report_date = datetime.now().strftime("%Y-%m-%d")
    subject = f"Stale Projects Report - {report_date}"

    if not grouped_jobs:
        html = f"<html><body><h2>{escape(subject)}</h2><p>No stale jobs found.</p></body></html>"
    else:
        html = build_report_html(
            subject,
            args.old_days,
            args.max_rows_per_group,
            grouped_jobs,
            group_totals_gib,
            total_count,
            total_gib,
        )

    output_path = Path(args.output)
    output_path.write_text(html, encoding="utf-8")
    print(f"Report written to {output_path}")

    recipients = [email.strip() for email in args.email_to.split(",") if email.strip()]
    if recipients:
        send_email(args.smtp_host, args.email_from, recipients, subject, html)
        print(f"Report emailed to {', '.join(recipients)}")


if __name__ == "__main__":
    main()
