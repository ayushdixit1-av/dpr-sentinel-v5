# 🛡️ DPR Sentinel v5.5 — Dual-Gate Hybrid Neuro-Symbolic DPR Verification Platform

[![Live Frontend](https://img.shields.io/badge/Frontend-GitHub%20Pages-09090b?style=for-the-badge&logo=github)](https://ayushdixit1-av.github.io/dpr-sentinel-v5/)
[![Live Backend](https://img.shields.io/badge/Backend-Render%20FastAPI-2563eb?style=for-the-badge&logo=fastapi)](https://dpr-sentinel-v5-api.onrender.com/api/health)
[![Swagger Docs](https://img.shields.io/badge/API%20Docs-OpenAPI%203.1-059669?style=for-the-badge&logo=swagger)](https://dpr-sentinel-v5-api.onrender.com/docs)
[![Database](https://img.shields.io/badge/Database-Neon%20PostgreSQL-00e599?style=for-the-badge&logo=postgresql)](https://neon.tech/)

**Dual-Gate Pre-Submission & NHAI Appraisal Workbench · Multi-Modal Reconciliation (PDF / Civil 3D Excel / GIS KMZ / CAD) · Declarative IRC/MoRTH/SoR Rule Packs · Hard AI Taint Propagation Gate · Locked 5-Role Register/Login RBAC**

> Built for **NHAI Innovation Hackathon 8.0** (Architecture Spec **v2.2**).  
> **Confidentiality Posture:** Zero official NH-753B sample files are published to this public repository. The public live sandbox runs exclusively on synthetic NH-44 packages; confidential DPR packages run strictly inside authenticated private workspaces or on-premise via `docker-compose.yml`.

---

## 🌐 Live Deployment Links

| Service | Live URL | Description |
| :--- | :--- | :--- |
| **Web Workbench (Frontend)** | https://ayushdixit1-av.github.io/dpr-sentinel-v5/ | Minimalist Dual-Gate SPA with Interactive Corridor Chainage Heatbar, `PDF.js` HTTP-206 Bounding-Box Viewer, 4-Tier NHAI Severities, and Live PostgreSQL Telemetry |
| **REST API (Backend)** | https://dpr-sentinel-v5-api.onrender.com | FastAPI Python service running the v2.2 Neuro-Symbolic Pipeline, `Semaphore(1)` Async Queue (`HTTP 202`), and Locked 5-Role Register/Login OTP RBAC |
| **Health Endpoint** | https://dpr-sentinel-v5-api.onrender.com/api/health | Live service, Neon PostgreSQL, Brevo OTP, and Gemini Vision status |
| **Interactive Swagger Docs** | https://dpr-sentinel-v5-api.onrender.com/docs | OpenAPI 3.1 explorer for every endpoint |

---

## 🏗️ 1. Dual-Gate Hybrid Neuro-Symbolic Architecture (v2.2)

```mermaid
flowchart TB
    subgraph Client["Layer 1 — Dual-Gate Workbench (GitHub Pages / Air-Gapped NIC)"]
        G1["Gate 1: Consultant Pre-Submission Linter<br/>Blocks CONFIRMED CRITICAL & NON_DIGITAL PDFs"]
        G2["Gate 2: NHAI Officer Appraisal UI<br/>Corridor Heatbar · Split PDF.js (HTTP 206) · Scrutiny Exports"]
    end

    subgraph Edge["Layer 2 — Hardened FastAPI Gateway & Async Queue"]
        AUTH["Locked 5-Role Register/Login RBAC<br/>Admin · Lead · Reviewer · Consultant · Viewer<br/>Brevo Email OTP + HS256 JWT (Zero Recovery Hole)"]
        Q["HTTP 202 Async Queue + Semaphore(1) RAM Guard<br/>Neon Idempotent Auto-Migrator · gc.collect()"]
        OBJ["ObjectStore Abstraction (HTTP 206 Byte-Range)<br/>MinIO/S3 Prod · DB Blob Fallback (<15 MB PoC)"]
    end

    subgraph Engine["Layer 3 — Hybrid Neuro-Symbolic Engine (Zero-LLM Engineering Math)"]
        EXT["Multi-Modal Extractors<br/>• H7 Vector-First Gate (>=80% digital text)<br/>• PyMuPDF C++ find_tables() + Cross-Page Stitcher<br/>• Dual-Pass Streaming Excel (openpyxl read_only=True)<br/>• GIS KMZ/KML + Selective ROI Gemini Vision (ai_tainted=True)"]
        DOM["Highway Domain Core<br/>• Track/Side Spatial Graph & Station Equations<br/>• Dual-Path Schedule-D Override (Tables + Demand Prose)<br/>• Pinned JSON IRC/MoRTH/SoR + TF-IDF & Stratified MAD (N>=8)"]
        GATE["H1 Hard AI Taint Cap & Fingerprint Gate<br/>• ai_tainted=True -> Hard-Capped at POTENTIAL<br/>• SHA-256 Finding Fingerprints + evidence_hash NEEDS_RE_REVIEW<br/>• Anti-Fatigue Parent Rollup + 4-Tier NHAI Severity"]
        EXT --> DOM --> GATE
    end

    subgraph Data["Layer 4 — Sovereign Persistence (Neon PoC → NIC MeghRaj Prod)"]
        PG[("PostgreSQL Normalized Evidence Graph<br/>projects · documents · ingestion_jobs · canonical_entities<br/>chainage_segments · schedule_deviations · findings · boq_items<br/>SHA-256 Hash-Chained audit_events")]
    end

    Client <--> Edge
    Edge --> EXT
    GATE --> PG
    Edge <--> PG
```

---

## 🛡️ 2. Eight-Point Adversarial Hardening Register (H1–H8)

| ID | Hardening Mechanism | How It Works in Live Code |
| :--- | :--- | :--- |
| **H1** | **Hard AI Taint Propagation Cap** | Any VLM/OCR/statistical anchor sets `ai_tainted=True` and hard-caps the finding at `POTENTIAL` (never `CONFIRMED`), requiring NHAI officer inspection. |
| **H2** | **Pinned SoR + Stratified MAD** | Deterministic regional/temporal MoRTH/State SoR rate bands (`N >= 1`) paired with unit/category-stratified MAD strictly when `N >= 8`. |
| **H3** | **Ground-Truth Scope Boundary** | Never outputs "Design Approved"; clean runs explicitly display `Pending Field & Geotechnical Appraisal` and every finding is stamped `MACHINE-GENERATED · FOR NHAI OFFICER REVIEW`. |
| **H4** | **Dual-Gate CI/CD Governance** | Gate-1 blocks `CONFIRMED CRITICAL` defects upfront for `CONSULTANT` submissions; Gate-2 unlocks NHAI officer sign-off (`REVIEWER` / `LEAD_ENGINEER` / `ADMIN`). |
| **H5** | **Dual-Path Schedule-D Engine** | Path A parses Schedule-D speed-restriction & clause deviation tables (preventing false positives on approved 80 km/h stretches); Path B attaches scoped Schedule-D prose strictly on IRC rule hits. |
| **H6** | **Track/Side Spatial Graph** | Models `MCW / SR_LHS / SR_RHS / RAMP`, bypasses, and Existing↔Design chainage mappings without naive 1:1 offsets. |
| **H7** | **Vector-First Anti-Gaming Gate** | Core deliverables (`DPR`, `SCHEDULE`, `BOQ`) must have `>= 80%` digital vector text; raster-flattened core PDFs are blocked at Gate-1 as `NON_DIGITAL_SUBMISSION`. |
| **H8** | **Pinned Regional/Temporal Rules** | Every project pins `(state_code, sor_year, irc_pack_version, circular_cutoff_date)` inside external JSON packs (`backend/app/rules/`) and hashes them into `evidence_hash`. |

---

## 🔐 3. Locked 5-Role Register & Login RBAC (Brevo Email OTP + HS256 JWT)

* **Only Register & Login Flows:** Clean two-tab **Register** (`/api/auth/register/*`) and **Log In** (`/api/auth/login/*`) via Brevo 6-digit Email OTP — **no password/role recovery endpoint**, and Login strictly preserves existing roles (preventing privilege escalation).
* **5 Locked Roles:**
  * `ADMIN` (NHAI HQ): Full access + user role directory (`PATCH /api/admin/users/{id}/role`) + project deletion.
  * `LEAD_ENGINEER` (NHAI PIU): Create pinned projects, upload DPR packages, Gate-2 sign-off, Brevo email briefs, exports.
  * `REVIEWER` (Technical): Upload DPR packages, run pipeline, Gate-2 sign-off, exports.
  * `CONSULTANT` (Gate-1): Create draft projects, run Gate-1 pre-submission linter, export Gate-1 register (**strictly blocked from Gate-2 officer sign-off**).
  * `VIEWER` (Read-Only): Inspect evidence and export reports only.

---

## 🚀 4. Local & Sovereign NIC MeghRaj On-Premise Deployment

### Run Locally (Development)
```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### Run Automated Regression Tests (`pytest`)
```bash
cd backend
pytest tests/test_v55_architecture.py -v
```

### Deploy 100% Sovereign On-Premise (NIC MeghRaj / AWS Mumbai)
```bash
docker compose up -d --build
```
Starts local **PostgreSQL 16**, **MinIO S3 ObjectStore**, **FastAPI Verification Engine**, and **Nginx Static Intranet UI** with zero external data egress.
