# RegTime — Point-in-Time Regulatory Intelligence (RBI & SEBI)

> **Tech Stack:** Python · FastAPI · PostgreSQL · pgvector · sentence-transformers · `BAAI/bge-small-en-v1.5` · `BAAI/bge-reranker-base` · Ollama (`qwen2.5:7b` / `llama3.2:3b`) · React · Docker Compose

---

## The Pitch

Most compliance chatbots answer *"what is the rule?"*. **RegTime** treats regulation as a timeline—with a validity interval (`effective_from` → `effective_to`), a lineage (`lineage_id`), and a delta (`clause_changes`)—and answers three harder questions, each with clickable citations:
1. **Current rule:** What is the rule valid today?
2. **Point-in-time (`as_of`):** What was the rule on any past date (e.g., *"as on 1 April 2022"*)?
3. **Change diff (`What Changed`):** Exactly what changed between two versions of a circular?

Every answer passes through a **calibrated similarity-threshold refusal gate** and a **citation & figure verifier** that checks numeric values, percentages, and amounts against the cited source chunks.

---

## Signature Features (F1–F5)

- **F1 — Point-in-Time (`as_of`) Bitemporal Retrieval**: Tracks `effective_from`, `effective_to`, and `lineage_id` on `documents`; closes intervals automatically on supersession/withdrawal; parses dates from natural-language questions via `dateparser` or the UI date picker.
- **F2 — Clause-Level Change Diff (`What Changed`)**: Aligns chunks across supersession pairs via cosine similarity + `difflib`, extracts numeric/date deltas (`clause_changes`), generates grounded summaries, and renders a side-by-side red/green diff view.
- **F3 — Structured Obligation Extraction & Review Queue**: Extracts limits, thresholds, deadlines, reporting duties, and prohibitions (`obligations`) with a strict literal-substring hallucination guard, plus a human-in-the-loop verification tab (`/admin`).
- **F4 — Citation & Figure Verifier**: Checks every figure/date in generated answers against cited chunks, triggers a single strict regeneration if unverified, and displays a verification badge (`Verified` / `Partially Verified` / `Unverified`).
- **F5 — Analyst Insights Dashboard & CSV Export**: Built on `query_log`, `feedback`, `documents`, `supersessions`, and `obligations` with p50/p95 latencies, refusal calibration histogram, regulatory change feed, and CSV export.

---

## Quick Start

### 1. Start LLM (College GPU Server via SSH Tunnel or Local Ollama)
```powershell
# On college GPU server:
ollama serve
ollama pull qwen2.5:7b

# On Windows laptop (keep open):
ssh -N -L 11435:localhost:11434 <user>@<college-server>
```

### 2. Configure & Start Docker Stack
```powershell
cd rag-compliance
cp .env.example .env
docker compose up -d --build db backend frontend
```

### 3. Ingest Circulars & Compute Diffs
```powershell
docker compose --profile ingest run --rm ingest
# Optional F2 diffs & F3 obligations:
cd backend
python -m ingest.diff_engine --db-url postgresql://raguser:ragpass@localhost:5433/ragdb
python -m ingest.extract_obligations --db-url postgresql://raguser:ragpass@localhost:5433/ragdb
```

Open:
- **RegTime UI**: `http://localhost:3000`
- **API Docs**: `http://localhost:8000/docs`

---

## Reproducible Benchmark (`TimeRegBench`)

Run all ablations (`A: naive` through `G: full`) with one command:

```bash
make bench DB_URL=postgresql://raguser:ragpass@localhost:5433/ragdb API_URL=http://localhost:8000
make update-readme
```

Results are committed under `backend/eval/results/YYYY-MM-DD/ablation.json` with git commit hash, model config, and 95% bootstrap confidence intervals.

## Measured Benchmark Results

<!-- BENCHMARK_TABLE_START -->
*Run `make bench && make update-readme` after ingesting your corpus to populate measured results from `backend/eval/results/latest_ablation.json`.*
<!-- BENCHMARK_TABLE_END -->

---

## Insights Dashboard SQL Queries (F5)

- **Usage & Refusal Rate:**
  ```sql
  SELECT COUNT(*) AS total_queries,
         COUNT(*) FILTER (WHERE COALESCE(refused, FALSE)) AS refused_queries,
         PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY total_ms) AS total_p95_ms
  FROM query_log;
  ```
- **Calibration Histogram:**
  ```sql
  SELECT ROUND((FLOOR(best_sim * 10) / 10)::numeric, 1) AS bucket,
         COUNT(*) FILTER (WHERE NOT COALESCE(refused, FALSE)) AS answered,
         COUNT(*) FILTER (WHERE COALESCE(refused, FALSE)) AS refused
  FROM query_log WHERE best_sim IS NOT NULL GROUP BY 1 ORDER BY 1;
  ```
- **Regulatory Change Feed:**
  ```sql
  SELECT s.new_doc_id, s.relation, s.old_doc_id, nd.effective_from
  FROM supersessions s
  JOIN documents nd ON nd.document_id = s.new_doc_id
  ORDER BY nd.effective_from DESC NULLS LAST;
  ```

---

> **Disclaimer:** RegTime is a research aid only and does not constitute legal or regulatory advice. Always verify against original RBI and SEBI circulars.
