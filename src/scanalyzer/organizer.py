"""
File organizer: builds output paths, copies/moves files, handles
copy-then-delete scheduling and retroactive moves for grouped types.
"""
from __future__ import annotations

import logging
import shutil
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from .config import FileHandlingMode, settings

log = logging.getLogger(__name__)


# ── Filename construction ──────────────────────────────────────────────────────

def build_filename(
    detected_date: Optional[str],
    family_members: list[str],
    description: str,
    suffix: str = ".pdf",
) -> str:
    """
    Produce a canonical filename:
        YYYYMMDD_name1_name2_description.pdf

    If no date was detected, use "00000000" as a placeholder so the file
    still sorts sensibly.
    """
    parts: list[str] = []

    date_str = detected_date if detected_date else "00000000"
    parts.append(date_str)

    # Normalise and deduplicate member names
    seen: set[str] = set()
    for name in family_members:
        key = name.lower().strip()
        if key and key not in seen:
            seen.add(key)
            parts.append(name.lower().strip())

    parts.append(description)

    return "_".join(parts) + suffix


def build_output_dir(category: str, subfolder: Optional[str] = None) -> Path:
    """
    Return (and create) the target directory:
        <output_folder>/<category>/[subfolder/]
    """
    base = Path(settings.output_folder) / category
    if subfolder:
        base = base / subfolder
    base.mkdir(parents=True, exist_ok=True)
    return base


def unique_path(directory: Path, filename: str) -> Path:
    """
    If `filename` already exists in `directory`, append _2, _3, … before the
    suffix until we find a free slot.
    """
    candidate = directory / filename
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    counter = 2
    while True:
        candidate = directory / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


# ── File operations ────────────────────────────────────────────────────────────

def place_file(
    source: Path,
    dest: Path,
) -> None:
    """
    Copy or move `source` to `dest` according to the configured mode.
    For copy_then_delete the actual deletion happens later via the scheduler.
    """
    mode = settings.file_handling_mode

    if mode == FileHandlingMode.move:
        log.info("Moving '%s' → '%s'", source.name, dest)
        shutil.move(str(source), str(dest))

    elif mode in (FileHandlingMode.copy, FileHandlingMode.copy_then_delete):
        log.info("Copying '%s' → '%s'", source.name, dest)
        shutil.copy2(str(source), str(dest))
        # Deletion (for copy_then_delete) is scheduled by the watcher
        # after it receives the delete_after_date from us.

    else:
        raise ValueError(f"Unknown file handling mode: {mode}")


def compute_delete_after_date() -> Optional[str]:
    """
    Returns the ISO-8601 date (YYYY-MM-DD) after which the original may be
    deleted, or None if mode is not copy_then_delete.
    """
    if settings.file_handling_mode != FileHandlingMode.copy_then_delete:
        return None
    d = date.today() + timedelta(days=settings.delete_after_days)
    return d.isoformat()


# ── Retroactive move ───────────────────────────────────────────────────────────

def move_to_subfolder(
    current_output_path: str,
    new_directory: Path,
) -> Path:
    """
    Move an already-placed output file into a new subfolder (used when the
    grouper discovers that a document belongs to an existing type group).

    Returns the new destination Path.
    """
    src = Path(current_output_path)
    if not src.exists():
        log.warning("Retroactive move: source '%s' not found, skipping", src)
        return src

    dest = unique_path(new_directory, src.name)
    log.info("Retroactive move: '%s' → '%s'", src, dest)
    shutil.move(str(src), str(dest))
    return dest


# ── Deferred deletion ──────────────────────────────────────────────────────────

def delete_original(original_path: str) -> bool:
    """
    Delete the original file.  Returns True on success, False if the file is
    already gone (treated as a benign race condition).
    """
    p = Path(original_path)
    if not p.exists():
        log.debug("Original '%s' already gone, nothing to delete", p)
        return True
    try:
        p.unlink()
        log.info("Deleted original: '%s'", p)
        return True
    except OSError as exc:
        log.error("Could not delete original '%s': %s", p, exc)
        return False
