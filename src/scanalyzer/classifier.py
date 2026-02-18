"""
LLM-based document classification.

Supports Anthropic, OpenAI, and Google providers via LangChain.
Returns a structured ClassificationResult from a PDFContent.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.language_models import BaseChatModel

from .config import LLMProvider, settings
from .pdf_processor import PDFContent

log = logging.getLogger(__name__)

# ── Result type ────────────────────────────────────────────────────────────────


@dataclass
class ClassificationResult:
    detected_date: Optional[str]          # YYYYMMDD or None
    family_members: list[str] = field(default_factory=list)
    category: str = "misc"
    description: str = ""                 # short snake_case label, ≤ 5 words
    # For document-type matching
    doc_type_name: str = ""               # human label, e.g. "Anthem EOB"
    doc_type_signature: str = ""          # compact fingerprint for similarity matching


# ── LLM construction ───────────────────────────────────────────────────────────

def _build_llm() -> BaseChatModel:
    provider = settings.llm_provider

    if provider == LLMProvider.anthropic:
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=settings.anthropic_model,
            api_key=settings.anthropic_api_key,
            max_tokens=1024,
        )

    if provider == LLMProvider.openai:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.openai_model,
            api_key=settings.openai_api_key,
            max_tokens=1024,
        )

    if provider == LLMProvider.google:
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.google_model,
            google_api_key=settings.google_api_key,
            max_output_tokens=1024,
        )

    raise ValueError(f"Unknown LLM provider: {provider}")


# Cache the LLM instance (it's stateless; re-creating on every call wastes time)
_llm: BaseChatModel | None = None


def get_llm() -> BaseChatModel:
    global _llm
    if _llm is None:
        _llm = _build_llm()
    return _llm


# ── Prompts ────────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are a document classification assistant. You will be given the content of a
scanned family document. Your job is to extract structured metadata from it.

Family members to watch for: {family_members}
Available categories:
{category_options}

Respond ONLY with a JSON object — no markdown, no explanation — with these fields:

{{
  "detected_date": "<YYYYMMDD or null>",
  "family_members": ["<name>", ...],
  "category": "<one of: {category_names}>",
  "description": "<snake_case, ≤5 words describing the document>",
  "doc_type_name": "<human-readable document type, e.g. 'Anthem EOB'>",
  "doc_type_signature": "<1-2 sentence description of what makes this type of document \
unique: issuing organization, document purpose, layout. Used to match future documents \
of the same type.>"
}}

Rules:
- detected_date: the primary date on the document (statement date, service date, etc.)
  in YYYYMMDD format, or null if not found.
- family_members: only names that actually appear in the document.
- category: pick the single best category.
- description: a short snake_case label, e.g. "eob_anthem_dental" or "car_registration".
- doc_type_name: a concise human label for this class of document.
- doc_type_signature: write it as if teaching a colleague to recognise this document type
  in the future.
"""

_USER_TEXT_PROMPT = """\
Please classify the following document text:

--- DOCUMENT START ---
{text}
--- DOCUMENT END ---
"""


def _build_user_message_text(content: PDFContent) -> HumanMessage:
    return HumanMessage(content=_USER_TEXT_PROMPT.format(text=content.text))


def _build_user_message_images(content: PDFContent) -> HumanMessage:
    """
    Build a multimodal message with base64 images (+ any extracted text).
    Works for Anthropic, OpenAI, and Google via LangChain's unified format.
    """
    parts: list = []

    if content.text.strip():
        parts.append({
            "type": "text",
            "text": f"Partial extracted text:\n{content.text}\n\nDocument page images:",
        })
    else:
        parts.append({
            "type": "text",
            "text": "Please classify the following scanned document pages:",
        })

    for b64 in content.page_images_b64:
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
        })

    return HumanMessage(content=parts)


# ── Main classify function ─────────────────────────────────────────────────────

def classify(content: PDFContent) -> ClassificationResult:
    """
    Send PDF content to the configured LLM and return a ClassificationResult.
    Raises on LLM or parsing errors (caller handles retries).
    """
    llm = get_llm()

    valid_categories = settings.starter_category_names
    category_options = "\n".join(
        f"- {name}: {desc}" if desc else f"- {name}"
        for name, desc in settings.starter_categories_list
    )

    groups = settings.family_members_groups
    if groups:
        # Show all aliases to the LLM so it can match any variant in the document
        family_str = ", ".join("/".join(aliases) for aliases in groups)
    else:
        family_str = "(none configured — extract any names you see)"
    system_msg = SystemMessage(
        content=_SYSTEM_PROMPT.format(
            family_members=family_str,
            category_names=", ".join(valid_categories),
            category_options=category_options,
        )
    )

    if content.is_image_based:
        user_msg = _build_user_message_images(content)
    else:
        user_msg = _build_user_message_text(content)

    log.debug(
        "Calling %s/%s (%s mode)",
        settings.llm_provider.value,
        settings.anthropic_model if settings.llm_provider == LLMProvider.anthropic
        else settings.openai_model if settings.llm_provider == LLMProvider.openai
        else settings.google_model,
        "image" if content.is_image_based else "text",
    )

    response = llm.invoke([system_msg, user_msg])
    raw = response.content if hasattr(response, "content") else str(response)

    result = _parse_response(raw, valid_categories)

    # Normalise any alias the LLM detected back to its canonical name, and deduplicate
    normalised: list[str] = []
    seen: set[str] = set()
    for name in result.family_members:
        canonical = settings.canonical_name(name) or name
        if canonical not in seen:
            seen.add(canonical)
            normalised.append(canonical)
    result.family_members = normalised

    return result


def _parse_response(raw: str, valid_categories: list[str]) -> ClassificationResult:
    """Parse the LLM JSON response, tolerating minor formatting noise."""
    # Strip any accidental markdown code fences
    clean = re.sub(r"```(?:json)?|```", "", raw).strip()

    try:
        data = json.loads(clean)
    except json.JSONDecodeError as exc:
        # Try to find a JSON object anywhere in the string
        match = re.search(r"\{.*\}", clean, re.DOTALL)
        if match:
            data = json.loads(match.group())
        else:
            raise ValueError(f"LLM returned non-JSON: {raw[:200]}") from exc

    # Validate / normalise
    detected_date = data.get("detected_date") or None
    if detected_date and not re.match(r"^\d{8}$", str(detected_date)):
        detected_date = None  # discard malformed dates

    category = str(data.get("category", "misc")).lower()
    if category not in valid_categories:
        category = "misc" if "misc" in valid_categories else valid_categories[0]

    family_members = [
        str(m) for m in (data.get("family_members") or [])
        if isinstance(m, str) and m.strip()
    ]

    description = str(data.get("description", "document")).strip()
    # Ensure snake_case and ≤ 5 words
    description = re.sub(r"[^\w]+", "_", description).strip("_").lower()
    description = "_".join(description.split("_")[:5])

    doc_type_name = str(data.get("doc_type_name", "Unknown")).strip()
    doc_type_signature = str(data.get("doc_type_signature", "")).strip()

    return ClassificationResult(
        detected_date=detected_date,
        family_members=family_members,
        category=category,
        description=description,
        doc_type_name=doc_type_name,
        doc_type_signature=doc_type_signature,
    )
