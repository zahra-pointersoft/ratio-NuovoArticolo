# Ratio extractor

Two services:

| Service | Input | Output | CLI | API |
|---|---|---|---|---|
| **extract articolo** | article PDF | the back-office "Nuovo articolo" form | `python -m ratio_extractor articolo <pdf or folder>` | `POST /extract-articolo` |
| **extract articolo quotidiano** | Word article (.docx, .doc) | Titolo, Alias, Sintesi, Testo intero, Autore | `python -m ratio_extractor articolo-quotidiano <docx>` | `POST /extract-articolo-quotidiano` |

## AI provider

One OpenAI-compatible client works with **Groq, OpenAI and Gemini**; choose in `.env`:

```
LLM_PROVIDER=openai          # groq | openai | gemini
OPENAI_API_KEY=...           # each provider has its own key / model lines:
OPENAI_MODEL=gpt-5.6-terra   #   GROQ_*, OPENAI_*, GEMINI_*  (empty model = provider default)
```
Provider-specific lines win over the generic `LLM_API_KEY` / `LLM_MODEL`, so switching `LLM_PROVIDER`
never sends one provider's key or model to another. Tests ignore all these settings.
`python -m ratio_extractor --list-models` shows the models your key can use; `--provider openai` overrides the
provider for one run. Reasoning models get `LLM_REASONING_EFFORT` (default `low`). OpenAI reasoning models are
sent without `temperature` (they only accept the default).

## Health check

| | |
|---|---|
| `GET /health` | liveness: the process answers, no external calls |
| `GET /health/ready` | database (`SELECT 1` + services count), LLM provider (models available, cached 60 s), dropdown lists (source, age, empty lists), data files. HTTP 200 for `ok`/`degraded`, 503 for `down` |
| `python -m ratio_extractor --health` | the same report in the terminal (exit code 1 when down) |

`degraded` = still works with limits (DB down → last saved lists; no LLM → rules only). `down` = cannot extract.

## Logs

`LOG_FORMAT=json` writes one JSON object per line; `LOG_FILE` adds a file rotated every midnight. Every line has the
request id (`X-Request-ID` header, generated if missing, returned in the response). One summary line per article:
file, code, template, service, fields to review, value sources, LLM model, LLM time and tokens, total time.
LLM calls, retries, rate limits and fallbacks are logged too. Article text, prompts and keys are never logged.

The API also rejects files over 25 MB and files whose content is not really a PDF / DOCX.

# extract articolo (PDF)

Reads a Ratio article PDF and fills the fields of the back-office **"Nuovo articolo"** form.
Output is JSON (for the bigger project) or an Excel review sheet.

**Approach: code first, LLM only where needed, a person checks.**

| Field | How | Where in the PDF |
|---|---|---|
| Codice, Numero rivista, Servizio, Data pubblicazione, Numero pagina rivista | code | footer: `RATIO AZIENDA [n. 1/2021 • 17242] … Aggiornato al 23.12.2020  25` or `RATIO N. 1/2021 - 17172-1  35` |
| Numero pagine articolo | code | page count |
| Titolo | code | largest text on page 1 |
| Tematica, Settore | code | page-1 header (`IMPOSTE DIRETTE   imposte e tasse`) or top-left theme (Ratio Azienda) |
| Parole chiave | code if the PDF has a "PAROLE CHIAVE" box, else **LLM** | |
| Sintesi | code: subtitle (Ratio Azienda) or intro paragraph (Ratio); **LLM** only if neither exists | |
| Autori | code when printed ("di Nome Cognome", "La Redazione") | often not in the PDF |
| Parole chiave Gold, Famiglie, Presenza di esempi | **LLM**, forced to choose from the dropdown lists | |
| Testo per ricerca | Sintesi + Parole chiave + Parole chiave Gold, **no punctuation or symbols** | |
| Testo intero per ricerca | full PDF text without footers, **no punctuation or symbols** | |
| Totale €, Formulari, Video, Articoli correlati, Note | not filled (editor) | not in the PDF |

Checkboxes and Ubiquità are not handled.

**AI fallback.** Any field the rules normally read from the PDF (Codice, Titolo, Servizio, Numero rivista,
Numero pagina, Data, Settore, Tematica, Autori, Parole chiave, Sintesi, and Capitolo/Sezione for books) that comes
out empty is sent to the AI provider in the same single request. Facts the AI could invent (Codice, Titolo, Numero rivista,
Numero pagina, Data, Autori) are kept **only if they are found in the PDF text**; otherwise they are discarded
and left for the editor. Dropdown fields must match the lists. Fields deliberately left empty by a rule
(e.g. keywords of a Rassegna) and editor-only fields (Totale €, checkboxes, Ubiquità, Formulari, Video,
Articoli correlati, Note) are never sent.

Every field carries `source` (pdf / llm / default / derived / missing), `confidence` and a `note`.
LLM output is capped at confidence 0.75, so it always shows up for review.

# extract articolo quotidiano (Word .docx / .doc) → Titolo, Alias, Testo intero

For articles delivered as Word files (e.g. Ratio Quotidiano). No AI and no database needed.
The editors' files come in two layouts, both recognised automatically (`layout` in the output):

**Free text** – the article written top to bottom:

| Part | How it is recognised |
|---|---|
| author line (optional) | first line is a name with Dott./Avv./Prof.… or a small heading with a name → `autore` |
| title | bold, underlined, Title/heading style or all caps; a plain line is accepted when the next one is the summary |
| summary (optional) | the paragraph after the title written all in italic, all in bold, or bold+italic |
| body | everything after; lists, bold subheadings and links are kept |
| signature (optional) | a short name at the end (`Stefano Natali`) → `autore`, removed from the body |

If the first line is plain text and is followed by plain text, the document has no title: the **file name**
becomes the title and the first line the summary, with a warning to check.

**Template form** – labels `Titolo`, `Sintesi` or `Sottotitolo`, `Approfondimento`, each followed by
the hint `[max N caratteri…]` and a box (a one-cell table) with the text. Each box is read by its label.

| Output | Rule |
|---|---|
| `titolo` | as written (no capitalisation changes) |
| `alias` | same rule as the back-office "Genera alias" button: lowercase, no accents, punctuation deleted, spaces → `-` (`INL: formazione…` → `inl-formazione-…`, `dell'atto` → `dellatto`, `4.0` → `40`). Checked on 370 existing articles |
| `sintesi` | summary / Sottotitolo (`descrizione` in tbldocumenti) |
| `testo_intero` | the body as HTML, written like `tbldocumenti.testoIntero`: `<p>`, `<strong>`, `<em>`, `<u>`, lists, `<br>`, accents as entities (`&egrave;`, `&rsquo;`), empty lines as `<p>&nbsp;</p>`; title, summary and signature excluded |
| `autore` | author line or signature, when present (to pick in Autori) |
| `warnings` | anything the editor should check |

Old `.doc` files are converted to `.docx` first with LibreOffice (`soffice`) or, on Windows, Microsoft Word
through `pywin32` (`pip install pywin32`). With neither installed the service answers with a clear error
asking for a `.docx`.

```bash
python -m ratio_extractor articolo-quotidiano article.docx --out article.json
python -m ratio_extractor articolo-quotidiano "C:\path\to\folder\*.docx"    # several files
curl -F "file=@article.docx" http://127.0.0.1:8000/extract-articolo-quotidiano
```

## Database first

Every run (CLI, API request, evaluation) starts by reading the lists from the back-office database:

| Field | Table |
|---|---|
| Servizio | `tblsottoservizi` (`testata`, or `descrizione` when empty) |
| Settore | `tblsettori` |
| Autori | `tblautori` |
| Parole chiave | `tblkeyword`: the AI may only choose among the tblkeyword entries that appear in the article text |
| Parole chiave Gold | `tblgoldkeyword` |
| Famiglie, Presenza di esempi | `tblcatalogazione` JOIN `tblcategoriecatalogazione` (categories "Famiglia" / "Presenza di esempi") |
| Numero rivista | `tblpubblicazioni`: exact lookup by service id + `numero` + `anno`; else name match on the newest 100 |
| Tematica | no table yet: `data/taxonomy.json` |

**Every value the AI returns is checked against its table** (Parole chiave, Gold, Famiglie, Esempi, Servizio,
Settore, Autori, Numero rivista); values not in the table are discarded and named in the cell note. Fields with no
table (Codice, Titolo, Data, Numero pagina) must instead be found in the PDF text. Autori must be both in the PDF
and in `tblautori`.

The lists are saved to `data/taxonomy_cache.json`; if the DB is down the last cache is used (the run prints
`Lists loaded from: database | cache | taxonomy.json`). The output JSON also carries `ids`: the database id of
every chosen value (`null` = not in the table yet), ready for saving.

Put the connection in `.env` (`DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`), then check it:

```bash
python -m ratio_extractor --db-check
```

It prints, for each table, the columns, the id column and the column used as the value, plus 5 sample values.
If a column is guessed wrong, set it in `data/db_tables.json` (e.g. `"name": ["nome", "cognome"]`).

## Setup

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env       # AI provider + key, database connection, logging
export GROQ_API_KEY=gsk_...   # Windows PowerShell: $env:GROQ_API_KEY="gsk_..."
```

## Use

```bash
# rules only (no API calls) - good for checking the parser
python -m ratio_extractor samples/ --no-llm --out results.xlsx

# full extraction with the configured AI provider
python -m ratio_extractor samples/ --out results.xlsx
python -m ratio_extractor samples/17242.pdf --out results.json

# which models can my key use?
python -m ratio_extractor --list-models

# try another model
python -m ratio_extractor samples/ --model openai/gpt-oss-20b --out oss20b.xlsx

# build a fair test set from the database (10 recent articles, editors' values) and list the PDFs to download
python -m ratio_extractor.testset --n 10 --out test10.xlsx

# accuracy against the editors' answers
python -m ratio_extractor.evaluate data/ratio_articles_dataset.xlsx samples/

# HTTP API for the bigger project  ->  http://127.0.0.1:8000/docs
uvicorn ratio_extractor.api:app --reload
curl -F "file=@samples/17242.pdf" "http://127.0.0.1:8000/extract-articolo?use_llm=true"

pytest -q      # tests (the AI provider is faked, no key needed)
```

In `results.xlsx`: **yellow** = check it, **grey** = default value, white = read from the PDF. Hover a cell to see where the value came from.

## Integrating into the bigger project

Call `ratio_extractor.pipeline.extract_articolo(path, llm=LLMClient())` and `ratio_extractor.articolo_quotidiano.extract_articolo_quotidiano(path)`. It returns an `ArticleForm` (Pydantic).
`form.to_form_json()` gives the values; `form.meta` gives source and confidence per field;
`form.needs_review()` lists the fields to show to the editor. Field names follow the Italian form labels.

## Data files (`data/`)

- `taxonomy.json`: allowed dropdown values. **`service`, `sector` and `ubiquity` are still empty.** Export them from the form:
  open the form, F12 → Console, run the snippet below and paste the result into the file.
  ```js
  copy([...document.querySelectorAll('select')].map(s => (s.name||s.id) + '\n' +
    [...s.options].map(o => o.text.trim()).filter(t => t && t !== 'Seleziona...').join('\n')).join('\n\n'))
  ```
  `theme` currently holds the Ratio Azienda themes only (the list changes with the service).
- `service_map.json`: footer name → Servizio / Numero rivista prefix. Only `RATIO` and `RATIO AZIENDA` are confirmed;
  the others (Lavoro, Revisori, Agenti, R-Evoluzione, Famiglia) are guesses to check.
- `examples.json`: the 2 articles already classified by the editors, used as examples in the prompt. Adding more improves the LLM.
- `db_tables.json`: which table/column feeds which field.
- `ratio_articles_dataset.xlsx`: the editors' answers for 17242 and 17172-1.

## Groq free tier (if LLM_PROVIDER=groq)

`llama-3.3-70b-versatile` is no longer free (Enterprise only). Defaults: `openai/gpt-oss-120b`, fallback `openai/gpt-oss-20b`,
both reasoning models run with `reasoning_effort=low` and 4096 output tokens. Rate limits are per model (e.g. gpt-oss-120b: 30 requests/min, 8K tokens/min). Each article is **one** request of
about 3–5K tokens (only the first ~9,000 characters are sent, `LLM_MAX_CHARS`). On a 429 the client waits and
retries, and switches to `LLM_FALLBACK_MODEL` if the main model is unavailable. Check your own limits in the Groq console.

## Known limits

- No capitalisation is applied: text is kept as printed in the PDF; values found in a table take the table's spelling.
- "Rassegna aggiornamenti" pages: all fields follow fixed rules (no LLM call); the date is a guess from "Aggiornata al".
- Ratio in Tasca (books): no date in the PDF; Capitolo and Sezione are filled from the header and the chapter tab.
- Opinion and tourism layouts (e.g. 27911, 27979) have no theme/sector header: those go to the LLM.
- In 17172-1 the editors entered `Numero pagine articolo = 0` while the PDF has 4 pages; the extractor writes 4.
- Only 2 labelled examples: enough to build, not to measure accuracy. Label ~30–50 more to get reliable numbers.
