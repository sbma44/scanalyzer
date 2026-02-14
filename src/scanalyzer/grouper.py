"""
Document-type grouper.

When a new document is classified, we check whether it matches an existing
document type already stored in the database. We use the LLM to compare
signatures (cheap: no images, just text).

If a match is found:
  - Assign the document to that type.
  - Move ALL prior documents of that type into a named subfolder (if not
    already in one), so the output folder stays tidy.

If no match is found:
  - Create a new document_type record.
  - The document goes into the category root for now.  Once a second document
    of the same type arrives, the grouper will create the subfolder and
    retroactively move both.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from langchain_core.messages import HumanMessage, SystemMessage

from . import database as db
from .classifier import ClassificationResult, get_llm
from .organizer import build_output_dir, move_to_subfolder

log = logging.getLogger(__name__)

# ── Subfolder naming ───────────────────────────────────────────────────────────

def _slugify(text: str) -> str:
    """Convert human text → safe directory name."""
    s = text.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_-]+", "_", s)
    return s.strip("_")[:40]


def _derive_subfolder(doc_type_name: str) -> str:
    return _slugify(doc_type_name) or "documents"


# ── LLM signature matching ─────────────────────────────────────────────────────

_MATCH_SYSTEM = """\
You are a document-type matcher. You will be given a new document's type
signature and a list of existing document-type signatures with their IDs.

Respond with ONLY a JSON object:
  {"match_id": <integer id or null>, "confidence": "<high|medium|low>"}

Return a match_id only when you are highly confident the new document belongs
to the same recurring series as an existing type (same issuing organisation,
same document purpose). If unsure, return null.
"""

_MATCH_USER = """\
New document signature:
{new_sig}

Existing types:
{existing}
"""


def find_matching_type(result: ClassificationResult) -> Optional[int]:
    """
    Returns the id of a matching document_type row, or None.
    Only called when there are existing types to compare against.
    """
    existing_types = db.get_all_document_types()
    if not existing_types:
        return None

    existing_lines = "\n".join(
        f"[{row['id']}] {row['name']}: {row['signature']}"
        for row in existing_types
    )

    llm = get_llm()
    sys_msg = SystemMessage(content=_MATCH_SYSTEM)
    user_msg = HumanMessage(
        content=_MATCH_USER.format(
            new_sig=result.doc_type_signature,
            existing=existing_lines,
        )
    )

    try:
        response = llm.invoke([sys_msg, user_msg])
        raw = response.content if hasattr(response, "content") else str(response)
        import json, re as _re
        clean = _re.sub(r"```(?:json)?|```", "", raw).strip()
        data = json.loads(clean)
        match_id = data.get("match_id")
        if match_id is not None:
            return int(match_id)
        return None
    except Exception as exc:
        log.warning("Type-matching LLM call failed: %s — treating as new type", exc)
        return None


# ── Main entry point ───────────────────────────────────────────────────────────

def assign_document_type(
    doc_id: int,
    result: ClassificationResult,
    current_output_path: str,
) -> tuple[int, Optional[str]]:
    """
    Determine (or create) the document_type for this document.

    Returns (type_id, subfolder_name).
    subfolder_name is None if there is only one known document of this type so
    far (we wait for a second before creating a subfolder).

    Side effect: if a match is found and a subfolder exists, ALL prior documents
    of that type are retroactively moved into the subfolder.
    """
    match_id = find_matching_type(result)

    if match_id is not None:
        # ── Matched an existing type ─────────────────────────────────────────
        type_row = db.get_document_type(match_id)
        subfolder = type_row["subfolder"]

        if not subfolder:
            # This is the second document of this type → create subfolder now
            subfolder = _derive_subfolder(type_row["name"])
            db.update_document_type_subfolder(match_id, subfolder)
            log.info("Created subfolder '%s' for type '%s'", subfolder, type_row["name"])

            # Retroactively move all prior completed docs of this type
            _retroactively_move_type(match_id, result.category, subfolder)

        # Also move the current document into the subfolder
        new_dir = build_output_dir(result.category, subfolder)
        new_path = move_to_subfolder(current_output_path, new_dir)
        db.update_output_path(doc_id, new_path.name, str(new_path))

        return match_id, subfolder

    else:
        # ── New type ─────────────────────────────────────────────────────────
        type_id = db.insert_document_type(
            name=result.doc_type_name,
            description=result.doc_type_signature,
            category=result.category,
            subfolder="",          # no subfolder until a second doc arrives
            signature=result.doc_type_signature,
        )
        log.info("Registered new document type [%d]: '%s'", type_id, result.doc_type_name)
        return type_id, None


def _retroactively_move_type(type_id: int, category: str, subfolder: str) -> None:
    """Move all previously placed files of type_id into the new subfolder."""
    docs = db.get_documents_by_type(type_id)
    if not docs:
        return

    new_dir = build_output_dir(category, subfolder)
    log.info(
        "Retroactively moving %d document(s) of type [%d] into '%s'",
        len(docs), type_id, new_dir,
    )

    for doc in docs:
        old_path = doc["output_path"]
        if not old_path:
            continue
        new_path = move_to_subfolder(old_path, new_dir)
        db.update_output_path(doc["id"], new_path.name, str(new_path))


