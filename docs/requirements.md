# SpotMyFile — Software Requirements Specification (SRS)

## 1. Purpose

This document defines the functional and non-functional requirements for SpotMyFile's initial release (MVP).

SpotMyFile is a local-first file discovery application for Linux. It allows users to find files using natural-language queries without needing to remember exact filenames or directory locations.

This document describes what the system must do, not the specific technologies used to implement it.

## 2. Functional Requirements

| ID | Requirement |
|---|---|
| FR-01 | Users must be able to search local files using natural-language queries. |
| FR-02 | The system must support keyword-based retrieval over indexed file content and metadata. |
| FR-03 | The system must support semantic retrieval using embeddings. |
| FR-04 | The system must combine keyword and semantic retrieval results into a unified ranked list using score fusion. |
| FR-05 | Search results must show filename, full path, relevance score and an explanation of why the result matched. |
| FR-06 | Results must include relevant text excerpts wherever available. |
| FR-07 | The system must discover new files during indexing. |
| FR-08 | The system must detect modified files and update their index entries. |
| FR-09 | The system must detect deleted files and remove stale entries. |
| FR-10 | The system must skip unchanged files. |
| FR-11 | Users must be able to trigger indexing manually. |
| FR-12 | The system must support automatic daily indexing. |
| FR-13 | Interrupted indexing must be recoverable without corrupting valid index data. |
| FR-14 | Users must be able to exclude files, directories, extensions and paths matching ignore patterns. |
| FR-15 | Failed files must be recorded with their paths and failure reasons. |
| FR-16 | The system must continue indexing other files when an individual file fails. |
| FR-17 | Users must be able to search the existing index without triggering indexing. |
| FR-18 | The initial user interface must be CLI-based. |
| FR-19 | The system may optionally use a locally hosted LLM, without requiring one. |

## 3. Non-Functional Requirements

| ID | Requirement |
|---|---|
| NFR-01 | All indexed data and application state must remain on the local machine. |
| NFR-02 | Core search and indexing must not depend on internet connectivity after dependencies and models are installed. |
| NFR-03 | Core functionality must work without an LLM. |
| NFR-04 | The application must operate on Linux. |
| NFR-05 | CPU and memory consumption must remain reasonable for a local application. |
| NFR-06 | The index must persist across application restarts. |
| NFR-07 | Indexing and search logic must remain independent of the CLI. |
| NFR-08 | A failure while processing one file must not interrupt the entire indexing operation. |

## 4. MVP File Support

### 4.1 Documents

Initial supported formats:

- PDF
- TXT
- DOCX
- Markdown (MD)

Search capabilities:
- Extracted text
- Keyword retrieval
- Semantic retrieval

### 4.2 Images

Initial supported formats:

- PNG
- JPG
- JPEG

Search capabilities:
- Filename
- Available metadata

OCR and visual-content search are deferred to a future release.

### 4.3 Other Files

Other file types will initially be searchable using available metadata:

- Filename
- File path
- Extension
- Available filesystem metadata

### 4.4 Explicitly Excluded from MVP

Source code is excluded from the initial release.

This includes:
- Python
- Java
- JavaScript and TypeScript
- C and C++
- Rust
- Other programming-language source files

Code-specific parsing, identifier search and code-aware chunking are also excluded.

Source code support may be reconsidered in a future release.

## 5. Search and Retrieval Requirements

The search system must support two retrieval approaches:

1. **Keyword retrieval:** Find files based on matching terms in indexed content and metadata.
2. **Semantic retrieval:** Find files based on conceptual similarity using embeddings.

The two retrieval result sets must be combined through score fusion.

The specific keyword algorithm, fusion algorithm, embedding model and storage technology are implementation decisions and are not mandated by this document.

A separate reranking stage is not mandatory for the MVP.

Search results must provide enough information for users to understand why a file was returned.

Relevance scores represent ranking indicators, not probabilities of correctness.

## 6. Indexing Requirements

The application must maintain a persistent local index.

It must:
- Discover new files.
- Detect and process modified files.
- Remove entries for deleted files.
- Skip unchanged files.
- Support manual indexing.
- Support automatic daily indexing.
- Recover safely from interrupted indexing.
- Record processing failures and allow future retries.

Indexing must be independent of search operations. Searching must never trigger a full directory scan or indexing operation.

## 7. Privacy and Local Storage

All application data must remain on the user's machine, including:
- File metadata and paths.
- Extracted text.
- Searchable chunks.
- Embeddings.
- Keyword and vector indexes.
- Indexing state and caches.

No cloud-based indexing, embedding generation or inference is permitted.

Core functionality must remain usable offline after dependencies and models are installed.

Users must be able to exclude directories, individual files, extensions and paths matching configured ignore patterns. Exclusions must apply to both manual and scheduled indexing.

## 8. Optional LLM Integration

LLM integration is optional.

- Core search and indexing must work without an LLM.
- Only locally hosted models may be used.
- Ollama may be supported as an optional inference backend.
- Search must continue working if the model is unavailable.
- Cloud LLM APIs are not permitted.

## 9. Error Handling and Reliability

When an individual file cannot be processed:
- Skip the problematic file.
- Record its path and failure reason.
- Continue processing other files.
- Retry it during a future indexing cycle.
- Preserve existing valid index data.

An individual file-processing failure must not interrupt the entire indexing operation.

## 10. User Interface

The initial interface will be CLI-based.

The underlying indexing and search engine must remain independent of CLI-specific code so that future interfaces can reuse it.

A desktop GUI is not part of the MVP.

## 11. Out of Scope

The following are excluded from the current release:

- Chatbot functionality.
- AI-generated answers based on indexed files.
- Cloud-based file indexing or search.
- Cloud LLM and embedding APIs.
- Mandatory LLM integration.
- MCP integration.
- LangGraph-based agent workflows.
- Desktop GUI.
- Source code indexing and code search.
- OCR and visual-content search for images.
- Features unrelated to local file discovery.

## 12. Open Decisions

The following decisions remain intentionally unresolved and will be addressed during architecture and detailed design.

| ID | Decision | Planned stage |
|---|---|---|
| OD-01 | Search response-time target | Performance design and benchmarking |
| OD-02 | Memory-consumption budget | Performance design and benchmarking |
| OD-03 | File-change detection strategy | HLD / LLD |
| OD-04 | Storage architecture for metadata, chunks and indexes | HLD |
| OD-05 | Linux background scheduling mechanism | HLD |
| OD-06 | Keyword retrieval implementation | HLD |
| OD-07 | Score-fusion algorithm | HLD / evaluation |
| OD-08 | Embedding model and inference implementation | HLD / evaluation |
| OD-09 | Chunking strategy | LLD |

Open decisions are not implementation commitments. They must be resolved and documented before the corresponding implementation work begins.

## 13. Acceptance Criteria

DOC-02 is considered complete when:

- [x] Functional requirements are documented.
- [x] Non-functional requirements are documented.
- [x] MVP file categories and formats are defined.
- [x] Source code support is explicitly excluded from the MVP.
- [x] Hybrid retrieval is established as the intended search approach.
- [x] Score fusion is distinguished from optional reranking.
- [x] Incremental and scheduled indexing behavior is defined.
- [x] Local-only storage and offline requirements are documented.
- [x] Optional LLM integration and its limitations are documented.
- [x] Error handling and exclusion behavior are defined.
- [x] Open technical decisions are tracked without prematurely selecting implementations.

---

**Document status:** Reviewed draft. Awaiting final approval before being treated as the requirements baseline.