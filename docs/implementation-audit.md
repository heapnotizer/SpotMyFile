# SpotMyFile — Existing Implementation Audit

This document records the current architecture, behavior, limitations, and technical gaps of the existing codebase (`Scout`) relative to the target direction defined in [product-scope.md](./product-scope.md).

---

## 1. End-to-End Indexing Flow

Indexing is driven interactively through the CLI loop in [scout.py](../scout.py#L232-L419) and runs before every search session.

### 1.1 Startup & Component Initialization
1. [scout.py](../scout.py#L7-L10) loads `.env` (`load_dotenv()`) and calls `Config.initialize()` ([src/config.py](../src/config.py#L59-L69)), creating cache and log directories.
2. The CLI `while True` loop prompts for:
   - **Intent**: `1` (Text Search), `2` (Face Recognition), `3` (Object Detection), or `4` (Exit).
   - **Target folder**: `folder_path`, defaulting to `os.getenv("FOLDER_PATH")`.
3. For Text Search (`intent == '1'`), the CLI prompts for an embedding model alias (`Config.MODEL_ALIASES`, currently only `"bgem3": "BAAI/bge-m3"`) and calls `create_text_scout(model_name)` ([scout.py](../scout.py#L41-L61)):
   - Instantiates `TextProcessor(model_name)` (model weights are lazy-loaded on first `.model` access).
   - Instantiates two `CacheManager` objects ([src/cache.py](../src/cache.py#L15-L39)), immediately unpickling `text_features_cache.pkl` and `content_cache.pkl` into memory.
   - Instantiates `TextContentExtractor`, `FileIndexer`, and `FileSearcher`.
   - Sets `self.bm25_initialized = False`.

### 1.2 Text Indexing Flow (`Scout.index_directory` → `FileIndexer.index_files`)
1. **Directory scan**: `FileSystem.get_files_in_directory()` ([src/utils.py](../src/utils.py#L13-L43)) walks `Path(directory).rglob("*")`, retains paths whose lowercase suffix is in `Config.FILE_EXTENSIONS` (`.pdf`, `.txt`, `.docx`, `.png`, `.jpg`, `.jpeg`), and filters out paths containing any `DEFAULT_EXCLUDE_KEYWORDS` substring or matching any `DEFAULT_EXCLUDE_FILENAMES`.
2. **Worker prompt**: `Scout.index_directory()` blocks on `input()` to request `workers` (default `max(1, cpu_count // 2)`) ([scout.py](../scout.py#L142-L146)).
3. **New-file filtering**: `FileIndexer.index_files()` ([src/file.py](../src/file.py#L37-L41)) checks only `not self.embeddings_cache_manager.contains(fp)`. If `new_files` is empty, indexing returns `0` immediately.
4. **Adaptive batching**: `create_batches()` ([src/utils.py](../src/utils.py#L45-L75)) partitions `new_files` into batches bounded by `batch_size=100` items and `max_batch_memory=100MB` (sum of `os.path.getsize(file_path)`).
5. **Phase 1 — Parallel text extraction**: For each batch, `FileIndexer` spawns a `ThreadPoolExecutor(max_workers=max_workers)` calling `TextContentExtractor.extract_text(file_path)` with `future.result(timeout=600)` ([src/file.py](../src/file.py#L56-L95)):
   - Cleans the extracted string with `TextProcessor.clean_text()`.
   - Skips any file with `len(cleaned) < 10`.
   - Stores raw extracted text in an in-memory `extracted_contents` dict and writes `(file_path, result)` to `content_cache_manager` under `self.lock`.
   - Calls `content_cache_manager.save_cache()` after each batch.
6. **Phase 2 — Batch embedding**: Iterates over the same `batches` ([src/file.py](../src/file.py#L108-L139)):
   - Reads `extracted_contents[file_path]`, re-runs `clean_text()`, and passes the batch list to `TextProcessor.encode_text(texts_to_embed)` ([src/text.py](../src/text.py#L52-L114)).
   - Truncates every string to `MAX_TEXT_LENGTH = 1000` characters, encodes in chunks of 16 (`SentenceTransformer.encode(..., batch_size=4)`), L2-normalizes the vectors, and writes `(file_path, emb)` to `embeddings_cache_manager` under `self.lock`.
   - Calls `embeddings_cache_manager.save_cache(force=True)` at the end.
7. **Post-indexing BM25 build**: Back in `Scout.index_directory()` ([scout.py](../scout.py#L171-L172)), if `self.content_cache.get_size() > 0` (and `paths` was non-empty), `self.text_searcher.initialize_bm25()` builds an in-memory `BM25Okapi` index across all keys currently in `content_cache` ([src/bm25.py](../src/bm25.py#L29-L44)).

### 1.3 Image Indexing Flows (`intent == 2` / `3`)
- Managed separately by `ImageIndexer` ([src/image.py](../src/image.py#L12-L206)) using `face_features_cache.pkl` and `object_features_cache.pkl`.
- **Face recognition (`intent == 2`)**: Loads images concurrently via `ThreadPoolExecutor`, then runs `face_recognition.face_encodings()` sequentially.
- **Object detection (`intent == 3`)**: Submits tasks to `ThreadPoolExecutor`, but acquires `self.lock` around `ImageFeatureExtractor.extract_object_features()` (YOLOv4 via OpenCV DNN), effectively serializing inference.

---

## 2. End-to-End Search and Ranking Flow

### 2.1 Text Search (`Scout.search` → `FileSearcher`)
1. **Query inputs** ([scout.py](../scout.py#L282-L318)): CLI prompts for `query`, search mode (`hybrid` or `vector`, default `hybrid`), `vector_weight` (default `0.7`, clamped to `[0.0, 1.0]`), and `top_k` (default `5`).
2. **Dispatch** ([scout.py](../scout.py#L181-L193)):
   - Calls `text_searcher.hybrid_search(..., top_k=top_k*2)` if `hybrid and self.bm25_initialized`.
   - Otherwise falls back to `text_searcher.search(..., top_k=top_k*2)`.
3. **Vector retrieval (`FileSearcher.search`)** ([src/file.py](../src/file.py#L266-L315)):
   - Calls `TextProcessor.encode_text(query)` ([src/text.py](../src/text.py#L46-L66)). Because `query` is a `str` (and `"bge"` is in `model_name.lower()`), `preprocess_query()` prepends `"Represent this sentence for searching relevant passages: "` before cleaning, truncating to `1000` chars, encoding, and L2-normalizing.
   - Fetches **all** keys from `embeddings_cache_manager` and computes `cosine_similarity` in batches of `1000` (`_compute_batch_similarities`, [src/file.py](../src/file.py#L166-L185)).
   - Sorts all cached files descending by cosine similarity and returns `[:top_k]` (`2 * user_top_k`).
4. **BM25 retrieval (`BM25Searcher.search`)** ([src/bm25.py](../src/bm25.py#L46-L63), [src/file.py](../src/file.py#L331-L344)):
   - Tokenizes `query.lower()` with `nltk.word_tokenize`.
   - Scores all documents in `content_cache` using `BM25Okapi.get_scores(query_tokens)` and takes the top `2 * user_top_k`.
   - Normalizes scores in `bm25_dict` by dividing by `max(bm25_dict.values())` when `max_bm25 > 0`, forcing the top BM25 hit to `1.0`.
5. **Score fusion (`FileSearcher.hybrid_search`)** ([src/file.py](../src/file.py#L347-L356)):
   - Forms the union of keys present in the top-`2k` vector results and top-`2k` BM25 results (any file missing from either top-`2k` receives `0.0` for that signal).
   - Computes:
     ```text
     combined_score = (vector_score * vector_weight) + (bm25_score * (1 - vector_weight))
     ```
   - Sorts descending and slices `[:top_k]`.
6. **Preview generation (`FileSearcher._generate_preview`)** ([src/file.py](../src/file.py#L187-L264)):
   - Looks up text in `content_cache_manager` (on cache miss, attempts `ContentExtractor.extract_text(file_path)` at line 200, which raises `NameError` because the class is `TextContentExtractor` and `extract_text` is an instance method—caught at line 262 as `"Preview generation failed"`).
   - Splits content on `\n\s*\n`, counts substring occurrences of cleaned query tokens per paragraph, selects the highest-scoring paragraph, and returns a `Config.PREVIEW_LENGTH` (`200`-char) window centered around the average match position (or the first 200 chars if no token matched).
7. **Post-search folder filtering** ([scout.py](../scout.py#L203-L213)):
   - Keeps results where `os.path.normpath(file_path).startswith(os.path.normpath(folder_path))` and returns `[:user_top_k]`. Because filtering runs after slicing globally to `2 * user_top_k`, multi-folder caches can yield fewer than `user_top_k` results.

### 2.2 Image Search (`ImageSearcher.search`)
- **Face recognition** ([src/image.py](../src/image.py#L237-L279)): Extracts face encodings from a query image path, brute-force compares `face_recognition.face_distance` against every cached encoding, converts to `1 - min(face_distance, 1.0)`, filters `> 0.4` (`Config.FACE_SIMILARITY_THRESHOLD`), and sorts descending.
- **Object detection** ([src/image.py](../src/image.py#L281-L319)): Looks up the exact lowercase `object_name` in YOLOv4 `coco.names`, scans cached detections for `class_id`, and ranks by maximum detection confidence.
- Note: [scout.py](../scout.py#L363-L411) passes `folder_path=folder_input` instead of `folder_path=folder_path` for image searches, and `plot_matching_images()` joins `folder_path` with full paths already returned from `rglob`.

---

## 3. What Is Indexed Per File Today

There is **no chunking** and **no file metadata** persisted or searched. Each file is represented as a single entry keyed solely by its `file_path` string:

| Store / Index | Key | Indexed Payload | Effective Scope / Truncation |
|---|---|---|---|
| `content_cache.pkl` ([src/cache.py](../src/cache.py), [src/file.py](../src/file.py#L85-L87)) | `file_path` | Raw extracted text (`str`) | Capped at `Config.MAX_CHARS = 15,000` chars during extraction; skipped if `< 10` cleaned chars |
| `text_features_cache.pkl` ([src/file.py](../src/file.py#L126-L129)) | `file_path` | Single 1D L2-normalized embedding (`np.ndarray`, 1024-d for `BAAI/bge-m3`) | Computed from `clean_text(text)[:1000]` (**first 1,000 chars only**, [src/text.py](../src/text.py#L55-L81)) |
| In-memory `BM25Searcher` ([src/bm25.py](../src/bm25.py#L29-L44)) | Index → `file_path` | `word_tokenize(content.lower())` tokens | Built ephemerally from `content_cache` (~15,000 chars); not saved to disk |
| `face_features_cache.pkl` ([src/image.py](../src/image.py#L124-L128)) | `image_path` | `{'face_encodings': list[np.ndarray]}` (128-d face vectors) | All detected faces in image |
| `object_features_cache.pkl` ([src/image.py](../src/image.py#L193-L198)) | `image_path` | `{'object_features': {'boxes', 'confidences', 'class_ids'}}` or `None` | YOLOv4 COCO detections with confidence `> 0.8` |

**Not indexed today:**
- Document chunks, page numbers, line numbers, or section offsets.
- File metadata (`mtime`, `ctime`, byte size, content hash, extension, MIME type).
- Filenames and directory path tokens (invisible to both BM25 and vector search).
- Embedding model identifier, extraction timestamp, or per-file failure records.

---

## 4. Supported Formats and Extraction Limitations

### 4.1 Currently Supported Formats
Defined in [src/config.py](../src/config.py#L28-L29) and dispatched in [src/extractor.py](../src/extractor.py#L157-L173):
- **Documents / Text**: `.txt`, `.pdf`, `.docx`
- **Images**: `.png`, `.jpg`, `.jpeg` (processed via Tesseract OCR when running text indexing, or via dlib/YOLOv4 in image intents). *(Note: docstring at [src/extractor.py](../src/extractor.py#L153) mentions `tiff, bmp`, but `Config.IMAGE_EXTENSIONS` omits them.)*

**Unsupported today:**
- Source code files (`.py`, `.js`, `.ts`, `.go`, `.rs`, `.c`, `.cpp`, `.java`, etc.).
- Structured/markup/plain-text formats (`.md`, `.json`, `.yaml`, `.toml`, `.csv`, `.xml`, `.html`, `.log`, `.sh`, `.sql`, extensionless files like `Makefile`/`README`).
- Other document formats (`.doc`, `.rtf`, `.odt`, `.pptx`, `.xlsx`, `.epub`).
- Generic "other files" fallback (filename/path/metadata indexing).

### 4.2 Extraction & Processing Limitations
- **Severe embedding truncation (`MAX_TEXT_LENGTH = 1000`)**: `TextProcessor.encode_text()` slices every text to 1,000 characters ([src/text.py](../src/text.py#L55-L81)), leaving up to 93% of extracted text unembedded.
- **Hard extraction cap (`Config.MAX_CHARS = 15000`)**:
  - `.txt` reads the entire file into memory before slicing `[:15000]` ([src/extractor.py](../src/extractor.py#L73-L74)).
  - `.docx` reads only `doc.paragraphs` and slices `[:15000]` ([src/extractor.py](../src/extractor.py#L145-L146)), ignoring tables (`doc.tables`), headers/footers, footnotes, and textboxes.
  - `.pdf` opens the file anew per page inside `process_page()` ([src/extractor.py](../src/extractor.py#L82)) and spawns a nested `ThreadPoolExecutor` inside Phase 1's `ThreadPoolExecutor`.
- **Fragile PDF OCR fallback & error injection**:
  - OCR triggers per page only when `not text.strip()` ([src/extractor.py](../src/extractor.py#L85)); pages with minimal selectable text alongside scanned content skip OCR.
  - Page extraction errors return `"[ERROR on page N]: ..."` as text ([src/extractor.py](../src/extractor.py#L90)), which gets indexed as normal file content if `>= 10` chars.
- **Image OCR gaps**: `OCRExtractor.extract_text_from_image()` accepts `dpi` but never uses it ([src/extractor.py](../src/extractor.py#L19-L35)), requires a system `tesseract` binary, and extracts no EXIF/visual metadata.
- **Destructive cleaning & code-unfriendly tokenization**: `clean_text()` lowercases and collapses all whitespace/newlines (`\s+` → `' '`) ([src/text.py](../src/text.py#L30-L35)), while `BM25Searcher` uses `nltk.word_tokenize` (not tuned for `snake_case`/`camelCase` identifiers and calls `nltk.download('punkt')` if missing).
- **Silent zero-vector poisoning**: When `encode_text()` fails on a batch, it emits zero vectors ([src/text.py](../src/text.py#L98)), which `FileIndexer` caches as valid embeddings (`emb is not None` at [src/file.py](../src/file.py#L127)).

---

## 5. Cache Consistency and File-Change Handling Behavior

- **No modification detection**: `FileIndexer` checks only `embeddings_cache_manager.contains(fp)` ([src/file.py](../src/file.py#L37)). Modified files are skipped indefinitely unless the cache `.pkl` file is manually deleted.
- **No deletion or exclusion cleanup**: Deleted, moved, renamed, or newly excluded files are never purged from `text_features_cache.pkl` or `content_cache.pkl`. Both vector search and BM25 iterate over all cached keys, so stale entries keep appearing in search results.
- **Image re-indexing bug**: `ImageIndexer` re-queues cached images whenever `features['face_encodings']` is empty (`[]`) or `features['object_features']` is `None` ([src/image.py](../src/image.py#L42-L45)), reprocessing images without faces or objects on every run.
- **Cache desynchronization & thread-safety gaps**:
  - `content_cache` and `embeddings_cache` are separate `OrderedDict` LRU caches (`max_cache_size=100,000`) saved independently; interruption between Phase 1 and Phase 2 or independent LRU eviction (`popitem(last=False)`) leaves them out of sync.
  - `CacheManager.get_item()` mutates `OrderedDict` order via `move_to_end(key)` on reads ([src/cache.py](../src/cache.py#L85-L90)), while `FileSearcher` and `ImageSearcher` read without acquiring `cache_lock`.
- **No model or schema versioning**: Vectors are stored without a model ID or config hash. Switching embedding models either raises `ValueError: Embedding dimension mismatch` ([src/file.py](../src/file.py#L180-L182)) or silently mixes vector spaces.
- **Linux path defect & rewrite overhead**:
  - `Config.CACHE_DIR` and `Config.LOG_DIR` use `os.getcwd() + '\\caches'` and `os.getcwd() + '\\logs'` ([src/config.py](../src/config.py#L7-L8)). On Linux, this creates literal `<cwd>\caches` and `<cwd>\logs` sibling directories relative to the working directory.
  - Auto-save in `CacheManager` only triggers when `items_since_save >= 50` AND `> 300s` have passed since `last_save_time` ([src/cache.py](../src/cache.py#L81-L83)), and every save rewrites the full pickle file (`O(N)` RAM and disk I/O).

---

## 6. Component Classification

| Component | Location | Decision | Notes |
|---|---|---|---|
| `CacheManager` | [src/cache.py](../src/cache.py) | **Replace** | Pickled in-memory `OrderedDict` cannot support incremental updates, deletions, metadata, chunk storage, crash recovery, or safe concurrent access. |
| `BM25Searcher` | [src/bm25.py](../src/bm25.py) | **Replace** | Ephemeral RAM-only index rebuilt from `content_cache`, requires `nltk` `punkt` download, and lacks code/identifier tokenization. |
| `FileIndexer` & `FileSearcher` | [src/file.py](../src/file.py) | **Replace** | Single-vector whole-file pipeline lacks chunking, incremental diffing, failure ledger, calibrated fusion, match explanations, and has preview/cache bugs. |
| `Scout` & CLI loop | [scout.py](../scout.py) | **Replace** (CLI) / **Refactor** (service layer) | Coupling `input()` prompts and mandatory index-before-search flows into `Scout` blocks instant search, scheduled indexing, and future desktop UI reuse. |
| `TextContentExtractor` & `OCRExtractor` | [src/extractor.py](../src/extractor.py#L15-L184) | **Refactor** | **Reuse** underlying extractors (`PyMuPDF`, `python-docx`, `pytesseract`), but remove the 15k cap, add code/markup/metadata extractors, fix DOCX tables/headers and PDF page handling, and emit structured errors. |
| `TextProcessor` | [src/text.py](../src/text.py) | **Refactor** | **Reuse** local `SentenceTransformer` pattern, but remove `MAX_TEXT_LENGTH = 1000`, support chunk batches, prevent zero-vector caching on failure, and **investigate** lighter default models than `BAAI/bge-m3`. |
| `Config` | [src/config.py](../src/config.py) | **Refactor** | Keep centralized configuration pattern; fix Linux `\\caches`/`\\logs` paths (use `platformdirs`), and add user-configurable directory/file/extension/glob exclusions. |
| `FileSystem` & `create_batches` | [src/utils.py](../src/utils.py#L9-L75) | **Refactor** | Add `is_file()` checks, stat/mtime/hash collection, and proper ignore-pattern matching; remove matplotlib GUI helpers ([src/utils.py](../src/utils.py#L82-L153)). |
| `Logger` | [src/logging.py](../src/logging.py) | **Refactor** | Fix log directory path, avoid configuring the root logger at import time, and separate operational logging from persistent per-file failure records. |
| `ImageFeatureExtractor`, `ImageIndexer`, `ImageSearcher` | [src/extractor.py](../src/extractor.py#L186-L293), [src/image.py](../src/image.py) | **Investigate** | YOLOv4 (manual weights) and dlib face-to-image lookup do not serve natural-language file discovery; [product-scope.md](./product-scope.md#L36) scopes images to filename/metadata initially, then OCR/visual search later. |
| `requirements.txt` | [requirements.txt](../requirements.txt) | **Investigate** | Contains Windows-only `pywin32==310`, Jupyter/IPython dev packages, `dlib`, `matplotlib`, and unused `textblob`; needs auditing for a lean Linux-only install. |

---

## 7. Technical Gaps Relative to Agreed Product Direction

Mapped against [product-scope.md](./product-scope.md):

1. **No chunking or full-document indexing (§1, §4, §6)**: Extraction stops at 15,000 chars and embeddings see only the first 1,000 chars; large documents and source files cannot be retrieved by content deeper in the file.
2. **Missing file categories & filename/metadata indexing (§3)**: Source code, Markdown/config files, and generic "Other files" (filename, path, extension, metadata) are not indexed; images lack filename/EXIF metadata search.
3. **No match explanations & flawed hybrid fusion (§1, §4)**: Search returns `(path, score, 200-char preview)` with no explanation of why a file matched (matched terms, filename vs content, semantic vs keyword contribution). Fusion truncates to top-`2k` before combining, normalizes BM25 by `max`, breaks preview generation on cache misses (`ContentExtractor` `NameError`), and applies folder filtering post-`top_k*2`.
4. **No incremental indexing or deletion sync (§5)**: Modified files are never re-indexed; deleted, moved, or newly excluded files stay in caches and search results indefinitely; model changes corrupt or crash search.
5. **No scheduled indexing, resumability, or instant decoupled search (§5, §9, §11)**: Search cannot run without first walking through the interactive CLI indexing flow; there is no daily background scheduler, no crash-safe resume, and `Scout` embeds `input()` prompts.
6. **Non-scalable storage & Linux compatibility bugs (§6, §11)**: Monolithic pickled `OrderedDict`s, literal `\caches` / `\logs` backslash paths on Linux, `pywin32` in dependencies, and runtime `nltk.download('punkt')` offline hazard.
7. **Coarse exclusions instead of user-configurable ignore rules (§6)**: Substring keyword matching (e.g., `"env"` falsely matching `development` or `environment`) instead of configurable directory, file, extension, and glob ignore patterns enforced across manual and scheduled runs.
8. **No structured error ledger or retry state (§8)**: Extraction/embedding failures are only written to text logs; PDF errors can be indexed as text; failed embedding batches poison the cache with zero vectors instead of recording `(path, reason)` for future retry.
9. **Missing optional local LLM hook (§4, §7)**: No optional local backend (e.g., Ollama) for query understanding/refinement with graceful fallback when unavailable.
