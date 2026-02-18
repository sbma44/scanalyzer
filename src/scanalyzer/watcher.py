"""
Input folder watcher and document processing pipeline.

Each scheduler tick:
  1. Scan input folder for new PDF files.
  2. Skip any already recorded in the DB (identified by SHA-256 hash).
  3. Insert new files as 'pending'.
  4. Process every pending document whose retry time has elapsed:
       a. Extract text / images from the PDF.
       b. Classify with the LLM.
       c. Determine/create a document type and optionally group into a subfolder.
       d. Copy/move the file to the output location.
       e. Mark 'completed' in the DB.
  5. On error: increment retry counter with exponential back-off.
     After max_retries, mark 'error' and send a failure email.
  6. Scheduled deletion pass: remove originals whose delete_after_date has passed.
"""
from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import database as db
from .classifier import classify
from .config import settings
from .grouper import assign_document_type
from .notifier import send_failure_email, send_success_summary
from .organizer import (
    build_filename,
    build_output_dir,
    compute_delete_after_date,
    delete_original,
    move_to_subfolder,
    place_file,
    unique_path,
)
from .pdf_processor import PDFContent, compute_hash, extract

log = logging.getLogger(__name__)


# ── Public entry points (called by the scheduler) ─────────────────────────────

def scan_and_process() -> None:
    """Full processing pass: discover new files + process pending documents."""
    _discover_new_files()
    _process_pending()


def run_delete_pass() -> None:
    """Remove originals whose scheduled delete date has arrived."""
    today = datetime.now(timezone.utc).date().isoformat()
    docs = db.get_documents_pending_delete(today)
    for doc in docs:
        original_path = doc["original_path"]
        if delete_original(original_path):
            db.mark_original_deleted(doc["id"])
            log.info(
                "Deleted original for doc [%d]: %s", doc["id"], original_path
            )
        else:
            log.error(
                "Could not delete original for doc [%d]: %s",
                doc["id"],
                original_path,
            )


# ── Discovery ──────────────────────────────────────────────────────────────────

def _discover_new_files() -> None:
    input_dir = Path(settings.input_folder)
    if not input_dir.exists():
        log.warning("Input folder does not exist: %s", input_dir)
        return

    for pdf_path in sorted(input_dir.glob("*.pdf")):
        if not pdf_path.is_file():
            continue
        try:
            file_hash = compute_hash(pdf_path)
        except OSError as exc:
            log.warning("Cannot hash '%s': %s", pdf_path.name, exc)
            continue

        if db.get_document_by_hash(file_hash) is not None:
            continue  # Already known

        doc_id = db.insert_document(
            original_filename=pdf_path.name,
            original_path=str(pdf_path),
            input_hash=file_hash,
        )
        log.info("Discovered new file [%d]: %s", doc_id, pdf_path.name)


# ── Processing ─────────────────────────────────────────────────────────────────

def _process_pending() -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    pending = db.get_pending_documents(now_iso)
    if pending:
        log.info("Processing %d pending document(s)", len(pending))

    for doc in pending:
        _process_one(doc)


def _process_one(doc: db.sqlite3.Row) -> None:
    doc_id = doc["id"]
    filename = doc["original_filename"]
    original_path = doc["original_path"]
    retry_count = doc["retry_count"]

    log.info("Processing [%d] '%s' (attempt %d)", doc_id, filename, retry_count + 1)
    db.set_processing(doc_id)

    try:
        content: PDFContent = extract(original_path)

        if not content.has_content:
            raise ValueError("PDF appears to be empty or unreadable")

        result = classify(content)

        # If the document contains no date, fall back to the file's creation
        # time (i.e. when it was scanned). st_birthtime is available on macOS;
        # other platforms fall back to mtime.
        if result.detected_date is None:
            stat = Path(original_path).stat()
            ts = getattr(stat, "st_birthtime", None) or stat.st_mtime
            result.detected_date = datetime.fromtimestamp(ts).strftime("%Y%m%d")
            log.debug("[%d] No document date found; using file timestamp: %s", doc_id, result.detected_date)

        output_filename = build_filename(
            detected_date=result.detected_date,
            family_members=result.family_members,
            description=result.description,
        )

        # Initially place into category root; grouper may move it
        initial_dir = build_output_dir(result.category)
        dest = unique_path(initial_dir, output_filename)

        place_file(Path(original_path), dest)

        delete_after_date = compute_delete_after_date()

        # Register in DB as completed (before grouper, so retroactive moves
        # can update the output_path)
        db.set_completed(
            doc_id=doc_id,
            detected_date=result.detected_date,
            family_members=result.family_members,
            category=result.category,
            description=result.description,
            document_type_id=None,  # filled in below
            output_filename=dest.name,
            output_path=str(dest),
            delete_after_date=delete_after_date,
        )

        # Group into a subfolder.
        # Member-organized categories (e.g. art): one subfolder per family member,
        # no document-type grouping.  All other categories use the type-grouper.
        if result.category in settings.member_organized_categories_list:
            subfolder = None
            if result.family_members:
                subfolder = result.family_members[0].lower()
                member_dir = build_output_dir(result.category, subfolder)
                new_path = move_to_subfolder(str(dest), member_dir)
                db.update_output_path(doc_id, new_path.name, str(new_path))
            type_id = None
        else:
            type_id, subfolder = assign_document_type(
                doc_id=doc_id,
                result=result,
                current_output_path=str(dest),
            )

        # Persist the document_type_id (None for member-organized categories)
        db.set_document_type(doc_id, type_id)

        # Re-read the (possibly updated) output path
        updated_doc = db.get_document_by_hash(doc["input_hash"])
        final_path = updated_doc["output_path"]
        final_filename = updated_doc["output_filename"]

        log.info(
            "Completed [%d] '%s' → '%s' (category=%s, type='%s', subfolder=%s)",
            doc_id,
            filename,
            final_filename,
            result.category,
            result.doc_type_name,
            subfolder or "(none yet)",
        )

        send_success_summary(
            filename=filename,
            output_filename=final_filename,
            category=result.category,
            description=result.description,
            detected_date=result.detected_date,
            family_members=result.family_members,
        )

        # For move mode, the file is already gone from input.
        # For copy_then_delete, the scheduler handles deferred deletion.
        # For copy, original stays.

    except Exception as exc:
        _handle_error(doc_id, filename, original_path, retry_count, exc)


# ── Error handling ─────────────────────────────────────────────────────────────

def _handle_error(
    doc_id: int,
    filename: str,
    original_path: str,
    retry_count: int,
    exc: Exception,
) -> None:
    error_msg = f"{type(exc).__name__}: {exc}"
    log.error("Error processing [%d] '%s': %s", doc_id, filename, error_msg)

    new_retry_count = retry_count + 1

    if new_retry_count > settings.max_retries:
        # Permanently failed
        log.error(
            "Document [%d] '%s' has exceeded max retries (%d). Marking as failed.",
            doc_id,
            filename,
            settings.max_retries,
        )
        db.set_failed(doc_id, error_msg)
        _move_to_error_folder(original_path, filename)
        send_failure_email(
            filename=filename,
            retry_count=new_retry_count,
            max_retries=settings.max_retries,
            error_message=error_msg,
            doc_id=doc_id,
        )
    else:
        # Exponential back-off: delay = backoff * 2^(retry_count)
        delay_seconds = settings.retry_backoff_seconds * (2 ** retry_count)
        next_retry_at = (
            datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
        ).isoformat()

        log.warning(
            "Document [%d] will retry at %s (attempt %d/%d)",
            doc_id,
            next_retry_at,
            new_retry_count,
            settings.max_retries,
        )
        db.increment_retry(doc_id, next_retry_at, error_msg)

        send_failure_email(
            filename=filename,
            retry_count=new_retry_count,
            max_retries=settings.max_retries,
            error_message=error_msg,
            doc_id=doc_id,
        )


def _move_to_error_folder(original_path: str, filename: str) -> None:
    error_dir = Path(settings.error_folder)
    error_dir.mkdir(parents=True, exist_ok=True)
    src = Path(original_path)
    if src.exists():
        dest = unique_path(error_dir, filename)
        try:
            shutil.copy2(str(src), str(dest))
            log.info("Copied failed file to error folder: %s", dest)
        except OSError as exc:
            log.error("Could not copy to error folder: %s", exc)
