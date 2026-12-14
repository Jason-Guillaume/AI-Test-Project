# Knowledge Center V2 Hardening — Performance Results

> **Tested Code SHA:** `a3829f60c2925d4e8d226a43bda7304f7061a2a4`  
> **Benchmark Script:** `backend/scripts/benchmark_knowledge_center.py`  
> **Fixture:** 305 synthetic documents / 2,141 active reader sections (including long CJK/English doc, repeated headings, zero-heading doc), `warm_iterations=10`, `llm_calls=0`, `peak_rss_mb=387.62 MB`, `seed_ms=1150.25 ms`.

## 1. Read & Preview Endpoint Comparison (V1 Baseline vs V2 Hardening)

| Endpoint | V1 Warm p95 (ms) | V2 Cold (ms) | V2 Warm p50 (ms) | V2 Warm p95 (ms) | V2 SQL Queries | V2 Payload (Bytes) | Target | Status |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `GET /overview` | 34.27 | 775.62 | 30.15 | **31.35** | 11 | 4,191 | <= 1,000 ms | **PASS** |
| `GET /catalog` (page_size=20) | 25.41 | 20.54 | 15.05 | **17.48** | 9 | 12,465 | <= 500 ms | **PASS** |
| `GET /documents/{id}/sections` | 22.90 | 20.85 | 16.26 | **19.11** | 11 | 10,895 | <= 500 ms | **PASS** |
| `GET /documents/{id}/content` | 15.55 | 12.02 | 11.82 | **12.32** | 7 | 704 | <= 500 ms | **PASS** |
| `GET /evidence/resolve` | 14.28 | 13.61 | 12.29 | **15.33** | 8 | 919 | <= 500 ms | **PASS** |
| `POST /summary-jobs/preview` (full-scope + budget plan) | 47.02 | 55.04 | 39.33 | **55.91** | 30 | 1,632 | Bounded <= 20 batch & 0 LLM | **PASS** |

## 2. Long-Section & Full-Scope Traversal Verification
- **65,000+ char section & 30,000-char single block (`test_v2_coverage_aggregation.py`)**: deterministically partitioned into non-overlapping bounded windows with 100% `source_chars_processed == source_chars_total`, tail sentinel preserved, zero oversized requests.
- **305-document KB full-scope traversal (`test_v2_coverage_aggregation.py`)**: paged metadata resolution (200/page) without loading full bodies; accurately reports `total_authorized=305`, `selected_count=20`, `remaining_count=285`, `continuation_available=True`.
- **External Provider / Multi-Process Host Mixed-Load Benchmark**: **NOT RUN** locally (no unauthorized paid LLM calls; scheduled in `server-acceptance.md`).
