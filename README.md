# scanalyzer

Automatically classifies and organises scanned family PDF documents using an LLM.
Drop a PDF into the input folder; it comes out named, dated, categorised, and
grouped by document type.

## What it does

1. **Watches** an input folder for new PDF files (configurable poll interval).
2. **Extracts** text from text-based PDFs, or renders pages as images for scanned
   documents, automatically choosing the best strategy per file.
3. **Classifies** each document with a multimodal LLM:
   - Detects the document date.
   - Identifies which family members are mentioned.
   - Assigns a category (from your configured `STARTER_CATEGORIES` list).
   - Generates a short snake_case description.
   - Produces a "type signature" used to group recurring document types.
4. **Renames** the file: `YYYYMMDD_member1_member2_description.pdf`
5. **Groups** documents by type into subfolders as patterns emerge — and
   retroactively moves earlier matches into the same subfolder.
6. **Retries** failed documents N times with exponential back-off, tracks status
   in a SQLite database, and emails you on each failure.

## Supported LLM providers

| Provider  | Default model              | Set `LLM_PROVIDER=` |
|-----------|---------------------------|---------------------|
| Anthropic | `claude-haiku-4-5-20250929` ⭐ | `anthropic`      |
| OpenAI    | `gpt-4o-mini`             | `openai`            |
| Google    | `gemini-1.5-flash`        | `google`            |

**Recommended default: Anthropic claude-haiku-4-5-20250929** — excellent at structured
output, multimodal, and typically < $0.01 per document.

## Quick start (single container, no Compose required)

### 1. Build

```sh
docker build -t scanalyzer .
```

### 2. Create a `.env` file

```sh
cp .env.example .env
# edit .env with your API key, family members, etc.
```

### 3. Run

```sh
docker run -d \
  --name scanalyzer \
  --restart unless-stopped \
  --env-file /path/to/.env \
  -v /volume1/scans/input:/data/input \
  -v /volume1/scans/output:/data/output \
  -v /volume1/scans/errors:/data/errors \
  -v /volume1/scans/db:/data \
  scanalyzer
```

Adjust the host paths (`/volume1/scans/…`) to wherever your NAS stores data.
The database file (`scanalyzer.db`) will be written to the `/data` mount.

### 4. View logs

```sh
docker logs -f scanalyzer
```

## File handling modes

| Mode               | Behaviour                                                      |
|--------------------|----------------------------------------------------------------|
| `copy`             | Copy to output; original stays in input (default)             |
| `move`             | Move to output; original is gone immediately                   |
| `copy_then_delete` | Copy to output; delete original after `DELETE_AFTER_DAYS` days|

## Output structure

```
/data/output/
├── medical/
│   ├── anthem_eob/          ← created after 2nd Anthem EOB is seen
│   │   ├── 20240315_emma_eob_anthem_dental.pdf
│   │   └── 20240401_bob_eob_anthem_dental.pdf
│   └── 20240110_alice_lab_results_quest.pdf
├── car/
│   └── 20231205_car_registration_dmv.pdf
└── house/
    └── 20240601_house_property_tax_bill.pdf
```

## Configuration reference

See [`.env.example`](.env.example) — every option is documented there.

### Starter categories

Use `STARTER_CATEGORIES` in `.env` to define your top-level output folders and
the category list used by the classifier.

Format:

```sh
STARTER_CATEGORIES=home:Household docs;school:School records;art:Artwork;scouts:Scouting docs;vehicles:Car and maintenance;medical:Healthcare;misc:Fallback
```

Notes:
- Descriptions are optional but recommended; they help the LLM classify more accurately.
- Categories are created under `OUTPUT_FOLDER` at startup.
- `misc` is always available as a fallback category.

## Database

SQLite at `DB_PATH` (default `/data/scanalyzer.db`). Tables:

- **`documents`** — one row per input file: status, retry count, classification
  results, output path, deletion schedule.
- **`document_types`** — one row per discovered recurring document type, with
  the LLM-generated signature used for future matching.

## Email notifications

Configure `SMTP_USER`, `SMTP_PASSWORD` (Gmail app password), and `NOTIFY_EMAIL`.
An email is sent on every processing failure and again when retries are exhausted.
Leave these unset to disable email entirely.
