# Knowledge and Memory

Councils can draw on two kinds of stored knowledge: **knowledge bases**, which hold documents you
upload, and **memory**, which holds short notes councils (or you) save to recall in later runs,
plus each agent's private scratchpad for the run in hand. Knowledge and memory are searched with
BM25 inside the database: no embedding service, vector store or external call is involved.

## Knowledge bases

```mermaid
flowchart LR
    U[Upload .md .txt .html .pdf] --> X[Extract text<br/>HTML stripped, PDF text layer]
    S[Upload .csv .tsv .xlsx] --> XS[One labelled line per row<br/>per sheet]
    X --> CH[Chunk<br/>800 characters, 150 overlap]
    XS --> CR[Chunk on row boundaries<br/>sheet and columns repeated]
    CR --> TK
    CH --> TK[Tokenise, drop stop words,<br/>count terms]
    TK --> DB[(knowledge_chunks)]
    Q[knowledge_search or<br/>GET /knowledge-bases/search] --> BM[BM25 rank]
    DB --> BM
    BM --> RP[Optional: RM3 expansion, RRF fusion,<br/>near-duplicate removal, MMR]
    RP --> R[Passages with citations<br/>knowledge base / document # chunk]
```

| Endpoint | Purpose |
| --- | --- |
| `POST /knowledge-bases` | Create a knowledge base |
| `GET /knowledge-bases`, `GET /knowledge-bases/{id}` | List, with document and chunk counts |
| `PATCH /knowledge-bases/{id}`, `DELETE /knowledge-bases/{id}` | Rename or delete (with its documents) |
| `POST /knowledge-bases/{id}/documents` | Upload one file (multipart field `file`) |
| `GET /knowledge-bases/{id}/documents`, `DELETE .../documents/{doc_id}` | List or remove documents |
| `GET /knowledge-bases/{id}/search?q=...&k=10` | Search one knowledge base (pipeline switches below) |
| `GET /knowledge-bases/search?q=...&kb=<id>&kb=<id>` | Search several, or all of yours |

Accepted files, up to 5 MB each:

| Kind | Extensions | How it is read |
| --- | --- | --- |
| Text | `.md`, `.markdown`, `.txt`, `.html`, `.htm` | UTF-8; HTML reduced to its text |
| PDF | `.pdf` | The text layer, up to 500 pages; scans without text and password-protected files are refused |
| Spreadsheets | `.csv`, `.tsv`, `.xlsx` | Every sheet, as described below |

Legacy and macro workbooks (`.xls`, `.xlsm`, `.xlsb`, `.ods`) are refused with `415`: save the sheet
as `.xlsx` or `.csv`. Limits: 2,000 chunks per knowledge base, 100 knowledge bases per account, and
`k` up to 50.

### Spreadsheets

Each sheet becomes a `## Sheet: <name> (N rows x M columns)` heading, a `Columns:` line taken from its
first non-empty row, and one line per row with every non-empty cell labelled by its column:

```text
## Sheet: Quotes (4 rows x 4 columns)
Columns: Vendor | Part | Price (INR) | Notes
Row 2: Vendor: SP Road A | Part: RX 9070 XT | Price (INR): 80000 | Notes: itemised
```

Chunks break only between rows and repeat the sheet heading and columns, so every search hit says
which sheet and columns it came from. Workbook formulas are read as their last computed values,
dates as ISO dates, and whole numbers without a trailing `.0`. CSV delimiters (`,` `;` tab `|`) are
detected, and files saved as Windows-1252 rather than UTF-8 are accepted. Bounds: 50 sheets, 50,000
rows, 200 columns; a workbook that would unzip to more than 200 MB (or 200 times its size) is
refused, and its XML is parsed with `defusedxml`.

### In a run

Agents with `knowledge_search` (most roles; see [Runs and Modes](runs.md#modes-and-tools)) search
your knowledge bases and get ranked passages labelled `[knowledge base/document#chunk]`, which they
are told to cite. They can restrict a search to named knowledge bases.

`knowledge_read` reads a whole document in order, by file name or document id, paged with
`start`/`next` for long documents. A spreadsheet comes back as its complete rows, so an agent can
compute totals, ranges and comparisons over the full table rather than over the passages a search
happened to return.

### Retrieval pipeline

A search scores chunks with Okapi BM25 (k1 1.5, b 0.75, with the non-negative IDF Lucene uses) and
can then run four more stages, all in pure Python with no model, embedding or network call, and
deterministic for the same data and query:

| Stage | What it does | Setting |
| --- | --- | --- |
| BM25 | Ranks every chunk that holds a query term | always |
| RM3 expansion | Takes the 10 best chunks as relevant, adds the 10 terms they share most, weighted 50/50 with the query, and ranks again | `expand` |
| Reciprocal Rank Fusion | Merges the plain and expanded rankings with `1 / (60 + rank)`, top 150 of each | with `expand` |
| Near-duplicate removal | Drops a chunk whose 64-bit SimHash is within 3 bits of a better one and shares half its terms, or that shares 85% of its terms | `dedup` |
| MMR | Re-orders the best `max(4k, 40)` chunks, balancing relevance against overlap with the chunks already picked (lambda 0.7) | `diversify` |

Fusion keeps chunks that match the original query ahead of chunks found only through expansion
terms, so expansion widens recall (a search for "refund" also finds the passage that only says
"reimbursement") without pushing exact matches down.

**Defaults.** `knowledge_search` runs every stage and returns 8 passages by default, 20 at most.
Agents can pass `expand=false` for exact-term matching or `diversify=false` to keep near-duplicates
and plain fused order. The REST endpoints keep plain BM25 order unless you add `expand=true`,
`dedup=true` or `diversify=true`; `k` defaults to 10 and goes up to 50 there. The small default for
agents follows the "Lost in the Middle" finding that models use evidence in the middle of a long
context poorly, so a few varied, well-ranked passages serve them better than many.

**Scores and provenance.** Every result keeps `score` (its BM25 score for the query) and adds:

```json
{
  "scores": {"bm25": 3.41, "bm25_expanded": 2.97, "rrf": 0.032787, "mmr": 0.7},
  "provenance": {
    "matched_by": ["query", "expansion"],
    "ranks": {"query": 1, "expansion": 2},
    "matched_terms": ["refund"],
    "expansion_terms": ["reimbursement"],
    "near_duplicates": 1
  }
}
```

and the response has a `pipeline` object: whether the query was expanded, the expansion terms and
their weights, how many candidates were fused, how many near-duplicates were removed, whether MMR
ran and whether the prefilter below was used. Agents see "via expansion: ..." on passages that
only expansion terms matched.

**Large scopes.** A search over at most 5,000 chunks scores all of them. Above that, the database
first narrows the scope to chunks whose text contains a query term (a case-insensitive `LIKE`), and
those are scored with the whole scope's chunk count and average length, so the ranking is the same
as a full scan; expansion terms are fetched the same way. The prefilter applies only when every
query term is plain ASCII (other queries are scanned whole), and a `LIKE '%term%'` still reads the
table, so it bounds the Python work rather than the database's. Either way at most 50,000 chunks,
the newest, are scored, and `truncated` says when more were left out.

**References.** S. Robertson and H. Zaragoza, "The Probabilistic Relevance Framework: BM25 and
Beyond" (2009); V. Lavrenko and W. B. Croft, "Relevance-Based Language Models" (SIGIR 2001) and
N. Abdul-Jaleel et al., "UMass at TREC 2004" (RM3); G. Cormack, C. Clarke and S. Buettcher,
"Reciprocal Rank Fusion Outperforms Condorcet and Individual Rank Learning Methods" (SIGIR 2009);
M. Charikar, "Similarity Estimation Techniques from Rounding Algorithms" (STOC 2002) and G. Manku,
A. Jain and A. Das Sarma, "Detecting Near-Duplicates for Web Crawling" (WWW 2007); J. Carbonell
and J. Goldstein, "The Use of MMR, Diversity-Based Reranking for Reordering Documents and
Producing Summaries" (SIGIR 1998); N. F. Liu et al., "Lost in the Middle: How Language Models Use
Long Contexts" (TACL 2024).

## Agent memory

Agents have two kinds of memory. **Short-term** memory is each member's private scratchpad for
one run. **Long-term** memory is the council's notes, kept across runs and recalled with the same
BM25 as knowledge bases. Neither makes a model call of its own.

| | Short-term: scratchpad | Long-term: memory items |
| --- | --- | --- |
| Tools | `scratchpad_write`, `scratchpad_read` | `memory_write`, `memory_search` |
| Scope | One member, one run | A council (or your council-less memory) |
| Stored | In the run process only | `memory_items` table |
| In the prompt | A compact view, every turn | Only what `memory_search` returns |
| Bounds | 24 notes, 4,000 characters (guardrails `memory.*`) | 2,000 notes per scope, 4,000 characters each |

Following the CoALA taxonomy (Sumers et al., 2023), the scratchpad is working memory and memory
items are **episodic** (what happened), **semantic** (facts, the default) or **procedural** (how
to do something). Procedural notes are text an agent reads, never instructions that run, and
every recalled note reaches the agent as untrusted tool output.

### Scratchpad

```mermaid
flowchart LR
    W[scratchpad_write<br/>add, replace by key or number,<br/>delete, clear] --> P[(Member's pad<br/>in RunContext)]
    P -->|over 24 notes or 4,000 chars| F[Fold the oldest notes<br/>into one-line headlines]
    F --> P
    P --> V[Compact view in the system<br/>prompt's per-turn tail]
    P --> R[scratchpad_read<br/>full text]
```

A member keeps its plan, open questions, partial results and decisions in its scratchpad. The pad
is shown in the volatile tail of the member's system prompt on every turn, each note clipped to
240 characters, so the notes stay in front of the agent and survive [history
condensing](guardrails.md) without a tool call; `scratchpad_read` gives the full text. Writing
with a `key` (`plan`, `open-questions`) replaces that note and moves it to the newest place.
Other members never see the pad, and it is gone when the run ends: what later runs should know
goes to `memory_write`. Every write is still recorded as a tool call in the run's events.

When the pad holds more than `memory.scratchpad_entries` notes or `memory.scratchpad_chars`
characters, the oldest notes are folded into a rolling summary: each becomes its headline (first
line, or a heading and the first sentence after it). The summary is capped at 800 characters,
the oldest headlines going first. This is MemGPT's working context with a recursive summary of
evicted content (Packer et al., 2023), made deterministic so folding costs no model call.

### Long-term memory

`memory_write` saves a note with optional `key`, `tags`, `kind`, `importance` (0 to 1, default
0.5), `expires_in_days` and `supersedes`:

- **Updates instead of duplicates.** A note with the same `key` in the same scope is updated in
  place (its kind, importance and expiry are kept unless new ones are given), and so is a keyless
  note with exactly the same text. The key is unique per scope in the database (`key_scope`), so
  two agents writing one key at the same moment still leave one note.
- **Contradictions are superseded, not deleted.** `supersedes` names an older note that the new one
  corrects. The old note is kept, marked `superseded_by`, and no longer recalled; deleting the
  newer note makes it current again. This is Zep's invalidate-not-delete rule (Rasmussen et al.,
  2025); the update-or-add choice is Mem0's (Chhikara et al., 2025) without the model call.
- **Expiry.** An expired note is never recalled. When a scope is full, its expired notes are
  deleted before a new note is refused.

`memory_search` recalls up to `k` notes (at most 20, and about 8,000 characters in all), optionally
of some `kinds`. Every live candidate in the scope (not expired, not superseded) is scored:

```text
rel   = bm25(query, note) / best bm25 among the candidates          relevance, 0..1
rec   = 0.5 ^ (hours since the note was written / half-life(kind))  recency, 0..1
imp   = importance                                                  0..1
use   = min(1, ln(1 + times recalled) / ln(21))                     usage, 0..1

score = 1.0 * rel + 0.4 * rec + 0.4 * imp + 0.2 * use         (notes with rel < 0.15 are dropped)
```

| Kind | Half-life |
| --- | --- |
| `episodic` | 168 hours (7 days) |
| `semantic` | 2,160 hours (90 days) |
| `procedural` | none: recency is always 1 |

The final pick is diversified with Maximal Marginal Relevance (Carbonell and Goldstein, 1998):
each next note maximises `0.7 * score / best score - 0.3 * its highest Jaccard similarity
(over word sets) to the notes already picked`, so a recall does not return several copies of one
fact. Each note an agent recalls has its `access_count` and `last_accessed_at` updated; the
note's write time, which recency is measured from, does not change. An empty query returns the
most recent notes.

Where the numbers come from:

- The weighted sum of recency, importance and relevance is the retrieval score of Generative Agents
  (Park et al., 2023), with BM25 in place of embeddings. Their decay of 0.995 per hour is a
  half-life of about 138 hours, close to the episodic default.
- Relevance weighs most, and the 0.15 floor stops recency or importance alone from surfacing an
  off-topic note: BM25 relevance is noisier than embedding similarity.
- The usage term echoes MemoryBank's reinforcement on recall (Zhong et al., 2023), kept as a small
  separate term so that often-recalled notes are not also kept artificially fresh.
- Few notes per recall: on LoCoMo (Maharana et al., 2024), the top 5 extracted facts beat larger
  sets.

The weights, floor and half-lives are starting points adapted from these papers, not values any of
them tested on council runs.

### Run episodes

With the guardrail `memory.episodic` set (on the council, or for one run), each completed
top-level run records one episodic note in its council's memory:

```text
Run of 2026-12-11: asked "Grid storage economics". Outcome: Grid storage: Costs fell 20% a year.
```

It is keyed by the run (`run:<id>`), written by `council`, with importance 0.4. As with Reflexion's
bounded memory of past trials (Shinn et al., 2023), only the newest are kept: a scope holds at
most 500 of these automatic episodes, dropping the oldest, and an episode never displaces a note
an agent or you wrote: with the scope full of those, nothing is recorded. Failed, halted and
cancelled runs and sub-councils record nothing.

### Memory API

| Endpoint | Purpose |
| --- | --- |
| `GET /memory` | List notes: `scope` (`all`, `council` or `global`), `council_id`, `q`, `kind` (repeatable), `active=true` to hide expired and superseded notes. A `q` within one scope is ranked as above, without counting as a recall. Other listings are newest first, up to `limit` (default 200, at most 500); a full page also returns `next_before` and `next_before_id`, to pass back as `before` and `before_id` for the next page |
| `POST /memory` | Add or update a note: `text`, `key`, `tags`, `council_id`, `kind`, `importance`, `expires_at`, `supersedes` |
| `PATCH /memory/{id}` | Change `text`, `tags`, `kind`, `importance` or `expires_at` (`null` clears it); `current: true` makes a superseded note current again |
| `DELETE /memory/{id}` | Remove a note |

Every note is returned with `kind`, `importance`, `access_count`, `last_accessed_at`,
`expires_at`, `expired`, `author_role` (the role of the member that wrote it) and
`superseded_by`, besides its `key`, `text`, `tags`, `run_id` and `created_by`. The web UI's
`/knowledge` page manages both knowledge bases and memory.

Write endpoints need the `knowledge:write` scope.

Sources: Park et al., *Generative Agents* (arXiv:2304.03442); Packer et al., *MemGPT*
(arXiv:2310.08560); Shinn et al., *Reflexion* (arXiv:2303.11366); Zhong et al., *MemoryBank*
(arXiv:2305.10250); Chhikara et al., *Mem0* (arXiv:2504.19413); Sumers et al., *CoALA*
(arXiv:2309.02427); Rasmussen et al., *Zep* (arXiv:2501.13956); Maharana et al., *LoCoMo*
(arXiv:2402.17753); Carbonell and Goldstein, *The Use of MMR, Diversity-Based Reranking* (SIGIR
1998).
