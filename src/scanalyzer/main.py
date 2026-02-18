"""
Entry point.

Sets up logging, initialises the database, then runs the APScheduler loop:
  - Every POLL_INTERVAL_SECONDS: scan input folder + process pending docs.
  - Every hour: run the deferred-deletion pass.
"""
from __future__ import annotations

import argparse
import logging
import shutil
import signal
import sys
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from .config import settings
from .database import init_db
from .watcher import run_delete_pass, scan_and_process


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="scanalyzer document organiser")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Wipe the output directory, error directory, and database before starting.",
    )
    return parser.parse_args()


def _reset_state() -> None:
    log = logging.getLogger(__name__)
    for folder in (settings.output_folder, settings.error_folder):
        p = Path(folder)
        if p.exists():
            shutil.rmtree(p)
            log.info("Reset: removed %s", p)
    db_file = Path(settings.db_path)
    if db_file.exists():
        db_file.unlink()
        log.info("Reset: removed database %s", db_file)


def _configure_logging() -> None:
    logging.basicConfig(
        level=settings.log_level.value,
        format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )
    # Suppress noisy third-party loggers at DEBUG level
    for noisy in ("httpx", "httpcore", "anthropic", "openai", "google"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _ensure_directories() -> None:
    for folder in (settings.input_folder, settings.output_folder, settings.error_folder):
        Path(folder).mkdir(parents=True, exist_ok=True)

    for category in settings.starter_category_names:
        (Path(settings.output_folder) / category).mkdir(parents=True, exist_ok=True)

    # Ensure DB directory exists
    db_dir = Path(settings.db_path).parent
    db_dir.mkdir(parents=True, exist_ok=True)


def main() -> None:
    args = _parse_args()
    _configure_logging()
    log = logging.getLogger(__name__)

    if args.reset:
        _reset_state()

    log.info("scanalyzer starting")
    log.info("  LLM provider : %s", settings.llm_provider.value)
    log.info("  File mode    : %s", settings.file_handling_mode.value)
    log.info("  Input        : %s", settings.input_folder)
    log.info("  Output       : %s", settings.output_folder)
    log.info("  Poll interval: %ds", settings.poll_interval_seconds)
    log.info("  Max retries  : %d", settings.max_retries)
    if settings.file_handling_mode.value == "copy_then_delete":
        log.info("  Delete after : %d day(s)", settings.delete_after_days)
    log.info("  Email alerts : %s", "yes" if settings.email_enabled else "no")

    _ensure_directories()
    init_db()

    # Run once immediately at startup so we don't wait a full interval
    log.info("Running initial scan…")
    try:
        scan_and_process()
    except Exception as exc:
        log.error("Initial scan failed: %s", exc)

    scheduler = BlockingScheduler(timezone="UTC")

    scheduler.add_job(
        scan_and_process,
        trigger=IntervalTrigger(seconds=settings.poll_interval_seconds),
        id="scan_and_process",
        name="Scan input folder and process pending documents",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )

    scheduler.add_job(
        run_delete_pass,
        trigger=IntervalTrigger(hours=1),
        id="delete_pass",
        name="Delete originals scheduled for removal",
        max_instances=1,
        coalesce=True,
    )

    def _shutdown(signum, frame):
        log.info("Received signal %d — shutting down…", signum)
        scheduler.shutdown(wait=False)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    log.info("Scheduler running. Press Ctrl-C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("scanalyzer stopped")


if __name__ == "__main__":
    main()
