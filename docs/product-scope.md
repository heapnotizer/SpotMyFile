# SpotMyFile — Product Scope

## 1. Overview

SpotMyFile is a local-first file discovery application for Linux.

It helps users find files using natural-language descriptions of their contents, purpose, or information they remember.

Instead of manually browsing directories or remembering exact filenames, users can describe what they are looking for and receive relevant file matches.

**Example:**

> That PDF containing my college internship certificate.

SpotMyFile returns matching files with their paths, relevant text excerpts, relevance scores, and explanations of why they matched.

SpotMyFile is a file discovery tool, not a chatbot or an answer-generation system.

## 2. Goals

- Make local files searchable using natural-language queries.
- Support both exact keyword matching and semantic similarity.
- Return relevant files and explain why they match.
- Keep indexing and search entirely local.
- Avoid unnecessary reprocessing through incremental indexing.
- Remain usable without an LLM or internet connection.

## 3. Supported File Categories

For the MVP, SpotMyFile supports three broad categories:

| Category | Search capabilities |
|---|---|
| Documents | Extracted text, keyword search, semantic search |
| Images | Filename and available metadata initially; OCR and visual search are deferred |
| Other files | Filename, path, extension, and available metadata |

Source code indexing and code search are explicitly excluded from the MVP and may be revisited in a future release.

Actual format support is documented in [requirements.md](./requirements.md) and will expand based on extraction capabilities.

## 4. Search and Retrieval

SpotMyFile will use hybrid retrieval, combining:

- **Keyword retrieval:** Matching terms in indexed content, filenames, and metadata.
- **Semantic retrieval:** Vector embeddings to find conceptually related content.
- **Score fusion:** Combine retrieval rankings into a unified result list.

Search results should include:

- File name.
- Full file path.
- Relevant content excerpt, where available.
- Relevance score.
- Explanation of why the result matched.

Relevance scores are ranking indicators, not probabilities of correctness.

An LLM may optionally improve query understanding, but it must never be required for core search.

## 5. Indexing

SpotMyFile will maintain a persistent local index.

### Incremental indexing

The indexing system must:

- Discover new files and index them.
- Detect modified files and update their indexed content.
- Detect deleted files and remove stale index entries.
- Skip unchanged files.
- Preserve the index between application restarts.

### Scheduled indexing

- Run automatically once a day in the background.
- Allow users to trigger manual indexing.
- Resume or safely recover from interrupted indexing operations.
- Keep indexing independent of search operations.

### Search behavior

Search must use the existing index and return results immediately.

A search request must not trigger a full directory scan or indexing operation.

## 6. Local Storage and Privacy

All application data must remain on the user's machine.

This includes:

- File metadata and paths.
- Extracted text.
- Searchable chunks.
- Embeddings.
- Keyword and vector indexes.
- Indexing state and caches.

No cloud-based indexing, embedding generation, or inference is permitted.

Users must be able to exclude:

- Directories.
- Individual files.
- File extensions.
- Paths matching ignore patterns.

Excluded files must not be indexed during scheduled or manual indexing.

## 7. LLM Integration

LLM integration is optional.

- Core indexing and search must work without an LLM.
- Only locally hosted models may be used.
- Ollama may be supported as an optional local inference backend.
- Search must continue working if the model is unavailable.
- No cloud LLM APIs are permitted.

## 8. Error Handling and Reliability

Indexing must be fault-tolerant.

If a file cannot be processed:

- Skip the problematic file.
- Record its path and failure reason.
- Continue processing other files.
- Retry the file during a future indexing cycle.
- Preserve existing valid index data.

A single extraction or indexing failure must not interrupt the entire indexing process.

## 9. User Interface

The initial interface will remain CLI-based.

Search and indexing functionality should be separated from CLI-specific code so that a future desktop interface can reuse the same underlying engine.

A desktop GUI is a possible future direction, not part of the current scope.

## 10. Out of Scope

The following are explicitly excluded from the current product scope:

- Chatbot functionality.
- AI-generated answers based on indexed files.
- Cloud-based file indexing or search.
- Cloud LLM and embedding APIs.
- Mandatory LLM integration.
- MCP integration.
- LangGraph-based agent workflows.
- Desktop GUI implementation in the current phase.
- Source code indexing and code search (excluded from MVP).
- OCR and visual-content search for images (deferred beyond MVP).
- Features that do not directly improve local file discovery.

## 11. Technical Constraints

- Linux-only application.
- Local-first architecture.
- Offline operation after required models and dependencies are installed.
- Reasonable CPU and memory consumption.
- Persistent local indexing.
- Incremental updates instead of unnecessary full re-indexing.
- Core search must not depend on an LLM.
- Retrieval and indexing logic must remain independent of the CLI.

Specific libraries, databases, embedding models, and indexing strategies will be selected after auditing the existing implementation.

## 12. Acceptance Criteria

This product scope is considered established when:

- [x] Product purpose and expected user workflow are documented.
- [x] Supported file categories and search capabilities are defined.
- [x] Hybrid retrieval is established as the search approach.
- [x] Incremental and scheduled indexing behavior is defined.
- [x] Local-only storage and offline requirements are documented.
- [x] Optional LLM integration and its limitations are documented.
- [x] Error handling and exclusion behavior are defined.
- [x] Current non-goals are explicitly documented.
- [x] Technical constraints are established without prematurely choosing implementation details.

---

**Document status:** Approved MVP baseline (DOC-01).