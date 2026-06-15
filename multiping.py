#!/usr/bin/env python3
"""
Multi-host reachability monitor.

This is a small sysadmin terminal utility for watching a list of hosts and
showing whether each one currently answers ICMP ping. It is intentionally simple:
no database, no dashboard, no service dependency.

Originally written during a switch maintenance window: while rerouting patch
cables for a subset of machines, having a live terminal view of which hosts were
up or down made it easy to confirm each cable move immediately without switching
windows or running manual pings. The host list came from an existing machine
inventory CSV and was passed in with --file.

Examples:
  ./multiping.py server01 printer01 10.0.0.5
  ./multiping.py --file hosts.txt --interval 2

Note:
  The ping command differs slightly across operating systems. The defaults here
  work on many Linux/macOS systems, and the timeout/count options can be changed
  with flags if needed.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
from queue import Queue
from threading import Thread


GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"


def clear_console() -> None:
    """Clear the terminal so each refresh reads like a live status screen."""
    os.system("cls" if os.name == "nt" else "clear")


def ping_host(hostname: str, count: str, timeout: str) -> bool:
    """Return True when ping exits successfully for a single host."""
    try:
        result = subprocess.run(
            ["ping", "-c", count, "-W", timeout, hostname],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0
    except OSError:
        return False


def worker(
    queue: Queue[str | None],
    statuses: dict[str, dict[str, object]],
    count: str,
    timeout: str,
) -> None:
    """Worker thread that pulls hosts from the queue and updates status."""
    while True:
        hostname = queue.get()
        if hostname is None:
            queue.task_done()
            break

        is_online = ping_host(hostname, count, timeout)
        with statuses[hostname]["lock"]:  # type: ignore[index]
            statuses[hostname]["status"] = "ONLINE" if is_online else "OFFLINE"
            statuses[hostname]["last_checked"] = time.strftime("%H:%M:%S")
        queue.task_done()


def load_hosts(args: argparse.Namespace) -> list[str]:
    """Load hosts from an optional file and positional command-line arguments."""
    hostnames: list[str] = []

    if args.file:
        try:
            with open(args.file, "r", encoding="utf-8") as host_file:
                hostnames.extend(line.strip() for line in host_file if line.strip())
        except FileNotFoundError:
            print(f"Error: host file not found: {args.file}", file=sys.stderr)
            sys.exit(1)

    hostnames.extend(args.hosts)

    # Preserve order while removing duplicates.
    return list(dict.fromkeys(hostnames))


def main() -> None:
    parser = argparse.ArgumentParser(description="Continuously ping multiple hosts.")
    parser.add_argument("hosts", nargs="*", help="Hostnames or IP addresses to ping.")
    parser.add_argument("-f", "--file", help="File with one hostname/IP per line.")
    parser.add_argument("--interval", type=float, default=1.0, help="Seconds between refreshes.")
    parser.add_argument("--threads", type=int, default=10, help="Maximum concurrent ping workers.")
    parser.add_argument("--count", default="1", help="Ping packet count per check.")
    parser.add_argument("--timeout", default="2", help="Ping timeout passed to ping -W.")
    args = parser.parse_args()

    hostnames = load_hosts(args)
    if not hostnames:
        print("Error: provide at least one host or --file.", file=sys.stderr)
        sys.exit(1)

    statuses: dict[str, dict[str, object]] = {
        host: {"status": "UNKNOWN", "last_checked": "-", "lock": threading.Lock()}
        for host in hostnames
    }
    queue: Queue[str | None] = Queue()

    thread_count = min(args.threads, len(hostnames))
    threads = [
        Thread(target=worker, args=(queue, statuses, args.count, args.timeout), daemon=True)
        for _ in range(thread_count)
    ]
    for thread in threads:
        thread.start()

    try:
        while True:
            for hostname in hostnames:
                queue.put(hostname)

            queue.join()
            clear_console()
            print("Multi-host reachability monitor\n")

            for hostname in hostnames:
                with statuses[hostname]["lock"]:  # type: ignore[index]
                    status = str(statuses[hostname]["status"])
                    last_checked = str(statuses[hostname]["last_checked"])
                color = GREEN if status == "ONLINE" else RED
                print(f"{color}{hostname:<40} {status:<8}{RESET} checked {last_checked}")

            print("\nPress Ctrl-C to exit.")
            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\nExiting...")
    finally:
        for _ in threads:
            queue.put(None)
        queue.join()
        for thread in threads:
            thread.join(timeout=2)


if __name__ == "__main__":
    main()
