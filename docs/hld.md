# SpotMyFile — High-Level Design (HLD)

## 1. Purpose and Scope

This document defines the high-level architecture for SpotMyFile's MVP (`rewrite-v2`), bridging the approved baseline in [product-scope.md](./product-scope.md) and [requirements.md](./requirements.md) with upcoming component-level Low-Level Designs (LLDs).

It answers:
- What the major system components are and what each owns.
- How indexing and searching operate independently.
- What data is persisted locally and how consistency is protected.
- Which core technologies were chosen for open architectural decisions (`OD-03`–`OD-08`), and why.

**Explicitly deferred out of this HLD:**
- Detailed SQL table definitions, Python module layouts, and class/method signatures (covered in per-epic LLDs).
- Chunking parameters such as chunk size, overlap, and boundary rules (`OD-09`, covered in the M3 LLD).
- Concrete numeric latency and memory targets (`OD-01`, `OD-02`, established during M5/M6 benchmarking).

---

## 2. Architectural Principles

Derived from `FR-01`–`FR-19`, `NFR-01`–`NFR-08`, and lessons documented in [implementation-audit.md](./implementation-audit.md):

1. **Decoupled Indexing and Search (`FR-17`):** Searching reads only the persisted index and never triggers directory scans or file processing.
2. **Engine Independence (`NFR-07`):** Core indexing and retrieval services contain no CLI-specific logic (`input()`, terminal formatting, exit codes), enabling future UIs without rewriting core behavior.
3. **Single Source of Truth (`FR-13`):** File state, failure tracking, extracted chunks, keyword index, and vectors live in one transactional local SQLite database so crash recovery does not rely on synchronizing separate files.
4. **Local-First and CPU-Friendly (`NFR-01`, `NFR-02`, `NFR-05`):** All storage and inference run locally on a standard CPU-only Linux machine with no cloud APIs or heavy daemon dependencies.
5. **Fault Isolation (`FR-15`, `FR-16`, `NFR-08`):** A single unreadable or corrupted file is recorded and skipped without halting the indexing cycle.
6. **Replaceable Boundaries:** Key external dependencies (embedding runtime, extractors, scheduler) sit behind narrow internal interfaces so implementations can evolve without rewriting the rest of the system.

---

## 3. System Components and Boundaries

```mermaid
flowchart TD
    CLI["CLI Entrypoint (spotmyfile)"] --> IndexSvc["Indexing Service"]
    CLI --> SearchSvc["Search Service (Read-Only)"]
    Timer["systemd User Timer (Daily)"] --> IndexSvc

    Config["Config & Exclusion Rules"] --> IndexSvc
    Config --> SearchSvc

    IndexSvc --> Lock["Writer Lock (fcntl.flock)"]
    IndexSvc --> Discovery["Discovery & File Registry"]
    IndexSvc --> Extraction["Extraction & Chunking"]
    IndexSvc --> Embedder["Embedding Provider (fastembed / ONNX)"]
    IndexSvc --> Storage["Storage Layer (SQLite + FTS5 + sqlite-vec)"]

    Discovery --> Storage
    SearchSvc --> Embedder
    SearchSvc --> Storage
    SearchSvc -. optional .-> LocalLLM["Optional Local LLM (Ollama)"]
```

### Component Responsibilities

| Component | Owns | Does NOT Own |
|---|---|---|
| **Config & Exclusions** | Watched directories, ignore/exclusion rules (`FR-14`), model settings, XDG Linux paths | Reading file contents or executing searches |
| **Discovery & File Registry** | Walking watched roots, enforcing exclusions, 2-stage change detection (`OD-03`), tracking deleted/failed files | Parsing PDFs/DOCX or running embeddings |
| **Extraction & Chunking** | Turning documents (`PDF`, `TXT`, `DOCX`, `MD`) into text chunks with source locations, and images/other files into metadata records | Writing to the database or deciding which files changed |
| **Embedding Provider** | Converting text chunks and search queries into normalized vectors via local CPU inference (`OD-08`), exposing `(model_id, dimensions)` | Caching, file management, or ranking |
| **Storage Layer** | Persistent SQLite database (`OD-04`), ACID transactions, schema/model versioning, `FTS5` keyword index (`OD-06`), `sqlite-vec` vector lookup | Business rules for exclusion or score fusion |
| **Indexing Service** | Acquiring single-writer lock, orchestrating discovery → extraction → embedding → storage commits, recording failures (`FR-15`) | CLI prompts or search ranking |
| **Search Service** | Read-only query execution (`FR-17`): keyword + semantic retrieval, Reciprocal Rank Fusion (`OD-07`), excerpt selection, match explanations (`FR-05`, `FR-06`) | Triggering filesystem scans or mutating the index |
| **CLI & Daily Scheduler** | Thin user/OS entrypoints (`FR-11`, `FR-12`, `FR-18`): parsing arguments, printing results, managing `systemd` user timer | Indexing logic or ranking algorithms |

---

## 4. Core Component Interactions

### 4.1 Indexing Flow (Manual or Daily Scheduled)

```mermaid
flowchart LR
    Start["Start Index Run"] --> Lock["Acquire Writer Lock"]
    Lock --> Scan["Walk Watched Roots + Apply Exclusions"]
    Scan --> Diff["Compare vs Registry (size + mtime_ns -> SHA-256)"]
    Diff --> Purge["Remove Deleted & Newly Excluded Files"]
    Diff --> Queue["Queue New, Modified & Retryable Failed Files"]
    Queue --> Process["Per File: Extract/Metadata -> Chunk -> Embed"]
    Process -->|Success| Commit["Atomic SQLite Commit (File + Chunks + FTS5 + Vectors)"]
    Process -->|Error| RecordFail["Record Failure Reason in Registry"]
    Commit --> Next["Continue Next File"]
    RecordFail --> Next
```

Key behavioral guarantees:
1. **Single-writer safety:** Both manual CLI runs and daily `systemd` runs acquire an OS file lock before modifying the database; if another index run is active, the second run exits cleanly instead of colliding.
2. **Incremental diffing (`OD-03`):**
   - Files matching stored `(size, mtime_ns)` are skipped without opening or hashing.
   - Files whose `(size, mtime_ns)` changed are hashed (`SHA-256`). If the hash matches the stored value, only `mtime_ns` is updated and expensive extraction/embedding is skipped.
   - Files missing from disk or newly matching an exclusion pattern are purged from all tables (`files`, `chunks`, `FTS5`, vectors) in a single transaction.
3. **Per-file transactional updates (`FR-13`, `FR-16`):** Each file's old chunks/vectors (if modified) and new chunks/vectors are committed together in a SQLite transaction. A mid-run interruption (`SIGINT`, crash, power loss) rolls back only the in-flight file while preserving all previously committed files.
4. **Category-aware processing:**
   - **Documents (`PDF`, `TXT`, `DOCX`, `MD`):** Full text extraction, chunking, `FTS5` indexing (filename, path, metadata, chunk text), and chunk embedding.
   - **Images (`PNG`, `JPG`, `JPEG`) and Other Files:** Filename, path, extension, and filesystem/available metadata indexed into `files` and `FTS5` (no OCR or visual embeddings in MVP).

### 4.2 Search Flow (Strictly Read-Only)

```mermaid
flowchart LR
    Query["User Query"] --> Check["Verify Index & Active Model Match"]
    Check --> OptLLM{"Optional Local LLM Enabled?"}
    OptLLM -->|Yes & Available| Rewrite["Expand/Clarify Query"]
    OptLLM -->|No / Unavailable| Direct["Use Original Query"]
    Rewrite --> Parallel
    Direct --> Parallel

    subgraph Parallel["Independent Retrieval"]
        KW["Keyword Search (SQLite FTS5 BM25)"]
        SEM["Embed Query (fastembed) -> Vector Search (sqlite-vec)"]
    end

    KW --> RRF["Reciprocal Rank Fusion (RRF)"]
    SEM --> RRF
    RRF --> Agg["Aggregate Chunk Hits to File Level"]
    Agg --> Explain["Attach Excerpt + Match Explanation + Rank Score"]
    Explain --> Results["Return Top-K Results"]
```

Key behavioral guarantees:
1. **Zero filesystem scanning (`FR-17`):** Search never inspects watched directories or starts extraction.
2. **Model consistency guard:** Before running semantic retrieval, Search verifies the active `EmbeddingProvider` `(model_id, dimensions)` matches the indexed vectors stored in SQLite metadata. If mismatched, it warns clearly (and can still fall back to keyword search) instead of failing silently or crashing as in the legacy implementation.
3. **Graceful optional LLM degradation (`FR-19`):** If Ollama is unconfigured or offline, search proceeds normally using the raw user query.
4. **Explainable ranking (`FR-05`, `FR-06`):** Results report filename, full path, RRF ranking indicator, why it matched (e.g., keyword match in filename/content, semantic similarity, or both), and the best matching text excerpt when available.

---

## 5. Conceptual Data Architecture

All persistent state lives in a single SQLite database file. Exact columns, indexes, and constraints will be defined in the M2–M5 LLDs.

| Conceptual Entity | Role |
|---|---|
| **Index Metadata** | Tracks schema version, active embedding `model_id`, vector `dimensions`, and last successful index run timestamp. |
| **File Registry (`files`)** | Tracks one record per discovered file: canonical path, category, size, `mtime_ns`, `sha256`, index status (`indexed`, `failed`), and timestamps. |
| **Failure Ledger** | Tracks per-file extraction/embedding failures: file path/ID, failed stage, error message, failure count, and next-retry eligibility (`FR-15`). |
| **Document Chunks (`chunks`)** | Ordered text segments belonging to a document file, carrying source locators (such as page number or character offset) for excerpts (`FR-06`). |
| **Keyword Index (`FTS5`)** | Persistent SQLite `FTS5` virtual table indexing filenames, paths, extensions/metadata, and chunk text for fast BM25 retrieval (`FR-02`). |
| **Vector Index (`sqlite-vec`)** | Persistent vector table storing chunk embeddings keyed to `chunk_id` and `file_id` for cosine/L2 similarity search (`FR-03`). |

---

## 6. Architectural Decisions Summary

The following table records the HLD-level technology decisions resolving `OD-03`–`OD-08` from [requirements.md](./requirements.md#L197-L212). Formal rationale and rejected alternatives will be captured in Architecture Decision Records (`DOC-05`).

| Open Decision | Chosen Approach | Key Reason |
|---|---|---|
| **`OD-03` File-change detection** | Two-stage `stat()` (`size` + `mtime_ns`) gate → `SHA-256` hash verification | Skips unchanged files at `stat()` speed while preventing wasted re-embedding when timestamps shift without byte changes. |
| **`OD-04` Storage architecture** | Single **SQLite** database (`FTS5` + `sqlite-vec`) | Eliminates multi-database sync bugs and provides atomic ACID crash recovery (`FR-13`) with zero background daemon. |
| **`OD-05` Linux scheduling** | **`systemd` user timer** (`Persistent=true`) + `fcntl.flock` lock | Zero idle RAM, catches up missed daily runs after laptop sleep/shutdown, no `sudo` required. |
| **`OD-06` Keyword retrieval** | **SQLite `FTS5`** (built-in BM25) | Persistent on-disk inverted index managed inside the same SQLite transactions as file updates and deletes. |
| **`OD-07` Score fusion** | **Reciprocal Rank Fusion (RRF)** | Rank-based combination avoids incompatible BM25 vs. cosine score scales and normalization distortion. |
| **`OD-08` Embeddings & runtime** | **`fastembed` (ONNX Runtime)** + lightweight English model (e.g., `BAAI/bge-small-en-v1.5`, 384-dim) | Optimized for CPU-only laptops, avoids multi-GB PyTorch dependencies, and stays behind an `EmbeddingProvider` interface. |

### Assumptions and Items to Verify in M1 / Benchmarking

- **Dependency verification (M1):** Confirm `sqlite-vec` and `fastembed` wheels install and load cleanly in the target Linux Python environment (with SQLite extension loading enabled).
- **Performance targets (`OD-01`, `OD-02`):** Exact search latency and peak RAM budgets will be benchmarked once M5/M6 are functional on a realistic local corpus; if exact vector scan in `sqlite-vec` exceeds acceptable latency at larger personal corpus sizes, the Storage boundary allows introducing an ANN index behind the same interface.
- **Chunking design (`OD-09`):** Chunk size, overlap, and document-boundary rules will be designed in the M3 LLD.

---

## 7. Linux Deployment and Runtime Layout

SpotMyFile follows the Linux **XDG Base Directory** specification (via `platformdirs`), fixing the relative Windows-style path bugs identified in [implementation-audit.md](./implementation-audit.md#L137-L139):

- **Config (`~/.config/spotmyfile/`):** User configuration (watched root directories, exclusion patterns, optional Ollama settings).
- **Data (`~/.local/share/spotmyfile/`):** Persistent SQLite index database and operational logs.
- **Cache (`~/.cache/spotmyfile/`):** Cached local ONNX embedding model weights and runtime writer lock file (`index.lock`).
- **Scheduler (`~/.config/systemd/user/`):** `spotmyfile-index.service` and `spotmyfile-index.timer` (`OnCalendar=daily`, `Persistent=true`), managed via CLI subcommands.

---

## 8. Privacy, Security, and Exclusions

- **No network dependency at runtime (`NFR-02`):** After initial package and embedding model installation, indexing and search run 100% offline.
- **Local-only data (`NFR-01`):** No file paths, extracted text, chunks, embeddings, or queries leave the machine. Optional LLM support (`FR-19`) is restricted to a local endpoint (such as local Ollama).
- **Consistent exclusion enforcement (`FR-14`):** Configured directory, file, extension, and glob ignore patterns are evaluated during discovery for both manual and scheduled runs. Previously indexed files that match newly added exclusion rules are automatically removed from the index on the next run.

---

## 9. Failure Handling and Recovery

| Failure Scenario | Expected System Behavior |
|---|---|
| **Corrupted, encrypted, or unreadable file** | Skip file, record `(path, stage, reason)` in the failure ledger, continue indexing remaining files (`FR-15`, `FR-16`), retry on subsequent runs. |
| **Crash / `Ctrl+C` mid-indexing** | In-flight SQLite transaction rolls back cleanly (`FR-13`); already-committed files remain intact; next run resumes incrementally without corrupting valid index data. |
| **Embedding batch failure** | Do not store zero vectors (fixing legacy zero-vector poisoning); fail that file's transaction and record it in the failure ledger for retry. |
| **Embedding model changed in config** | Detect mismatch against SQLite `Index Metadata` (`model_id`, `dimensions`) before mixing vector spaces; require/trigger re-embedding cleanly while keeping keyword search usable. |
| **Concurrent manual + scheduled run** | `fcntl.flock` prevents overlapping index writes; the second invocation reports an active index run and exits safely. |
| **Optional local LLM unavailable** | Log warning and continue hybrid search normally without LLM query expansion (`FR-19`). |

---

## 10. Acceptance Criteria (DOC-03)

- [x] System boundaries and major components are defined with clear responsibilities.
- [x] Indexing and search flows are decoupled and documented.
- [x] Conceptual data entities and single-store transactional model are documented.
- [x] Architectural open decisions (`OD-03`–`OD-08`) are addressed with rationale.
- [x] Linux runtime layout, privacy boundaries, and failure recovery behavior are defined.

---

**Document status:** Approved baseline (DOC-03).
