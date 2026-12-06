<table>
  <tr>
    <td width="88" align="center" valign="middle">
      <img src="docs/assets/dpr-sentinel-shield.jpg" alt="DPR Sentinel Shield Logo" width="74" />
    </td>
    <td valign="middle">
      <h1 style="margin:0; border:none;">DPR Sentinel v5.5 — Neuro-Symbolic Highway DPR Appraisal Platform</h1>
      <p style="margin:6px 0 0 0;">
        <strong>Submission Track:</strong> NHAI Innovation Hackathon 8.0 &mdash; <em>AI-Based Platform for Review of DPR &amp; Technical Schedules</em><br/>
        <strong>Architecture Spec:</strong> v2.2 &nbsp;|&nbsp; <strong>Verification Paradigm:</strong> Deterministic Zero-LLM Engineering Math + Bounded Vision ROI
      </p>
    </td>
  </tr>
</table>

<p align="left">
  <a href="https://ayushdixit1-av.github.io/dpr-sentinel-v5/"><img src="https://img.shields.io/badge/Frontend-GitHub%20Pages-09090b?style=for-the-badge&logo=github" alt="Live Frontend"/></a>
  <a href="https://dpr-sentinel-v5-api.onrender.com/api/health"><img src="https://img.shields.io/badge/Backend-Render%20FastAPI-2563eb?style=for-the-badge&logo=fastapi" alt="Live Backend"/></a>
  <a href="https://dpr-sentinel-v5-api.onrender.com/docs"><img src="https://img.shields.io/badge/API%20Docs-OpenAPI%203.1-059669?style=for-the-badge&logo=swagger" alt="Swagger Docs"/></a>
  <a href="https://neon.tech/"><img src="https://img.shields.io/badge/Database-Neon%20PostgreSQL-00e599?style=for-the-badge&logo=postgresql" alt="Database"/></a>
</p>

> **Confidentiality Posture:** Public repositories and the guest sandbox contain **synthetic NH-44 corridor deliverables** alongside a sanitized NH-753B benchmark telemetry indicator. No proprietary raw NH-753B DPR documents or third-party user records are published in this tree; sovereign field deployments run air-gapped via [`docker-compose.yml`](docker-compose.yml).

---

## Executive Abstract & Problem Framing

Under NHAI Innovation Hackathon 8.0, Technical Appraisal Committees and Project Implementation Units (PIUs) face the mandate of scrutinizing complex **Detailed Project Reports (DPRs)** spanning 500&ndash;2,000+ pages alongside interdependent **Technical Schedules (A, B, C, and D)**, **Civil 3D curve &amp; vertical profile spreadsheets**, **GIS alignment files (`.kmz`/`.kml`)**, **engineering drawings (GADs)**, and multi-crore **Bills of Quantities (BOQs)**. Manual cross-checking at scale suffers from inspection fatigue, while standalone generative LLMs or generic RAG wrappers hallucinate floating-point arithmetic, truncate multi-sheet schedules, and lack verifiable page bounding-box traceability.

**DPR Sentinel v5.5** resolves this reliability gap with a **Dual-Gate Hybrid Neuro-Symbolic Architecture**: **100% of numeric calculations, chainage interval math, IRC/MoRTH threshold checks, Excel error detection, and BOQ audits execute deterministically in Python** anchored to exact PDF bounding boxes (`[x0, y0, x1, y1]`) and file SHA-256 checksums. Optional multimodal Vision AI is strictly sandboxed to low-DPI/scanned drawing regions and hard-capped as `POTENTIAL / NEEDS_MANUAL_VERIFICATION` until an NHAI officer signs off.

### Verified Engineering Claims & Benchmark Outcomes

| Benchmark / Capability | Measured Result | Engineering Proof |
| :--- | :--- | :--- |
| **Synthetic Ground Truth (`NH-44`)** | **6/6 Anomaly Categories Caught · ₹1,91,76,000 Exposure** | Deterministic detection of span mismatch (`BC-14`), clearance gap (`VUP-02`), shoulder width violation (`1.25 m < 1.50 m`), Item `4.08` math error (`+₹1.00 Cr`), Item `7.09` duplicate (`₹91.76L`), and missing Schedule-B annexure (`Precision = 1.00`). |
| **Unseen Real DPR Stress Test (`NH-753B`)** | **10 Documents in `65.72s` · 25 Findings · Gate-1 `BLOCKED`** | Trapped `2.00 m` 3-way end-station drift (`Km 172+900`), `57` TCS gaps/overlaps across `271` intervals, **`1,373` live Excel formula errors** (`#N/A`, `#DIV/0!`, `#REF!`), `12` short tangents (`0.167 m` min), `4` gradient violations (`>3.3%`), &amp; Schedule-D `80 km/h` advisories (`7` curves). |
| **Governance &amp; Anti-Gaming** | **5-Role RBAC + SHA-256 Hash-Chained Audit Log** | Enforces digital vector quality gates, preserves approved R1 findings on unmodified R2 evidence hashes, and blocks `CONSULTANT` self-sign-off at API level. |

---

## Live Deployment Portals

| Service | Endpoint | Purpose |
| :--- | :--- | :--- |
| **Web Workbench (SPA)** | https://ayushdixit1-av.github.io/dpr-sentinel-v5/ | Dual-Gate UI with Leaflet corridor map, PDF.js bounding-box Evidence Inspector, BOQ waterfall, and NHAI brief exports |
| **REST API Engine** | https://dpr-sentinel-v5-api.onrender.com | FastAPI neuro-symbolic verification backend with `5`-role JWT/OTP RBAC &amp; PostgreSQL evidence graph |
| **System Health Check** | https://dpr-sentinel-v5-api.onrender.com/api/health | Live status reporting database connectivity, auth flows, Brevo SMTP, and Gemini Vision secret readiness |
| **OpenAPI 3.1 Docs** | https://dpr-sentinel-v5-api.onrender.com/docs | Interactive schema &amp; request tester for all endpoints |

---

## Platform Visual Preview (Compact Side-by-Side Showcase)

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="docs/assets/ui-overview-workbench.png" alt="Overview GIS Corridor & Gate-1 Telemetry" width="100%" />
      <br/><sub><strong>Overview Workbench (NH-44):</strong> Leaflet corridor alignment pins, Gate-1 Blocker banner, Severity Donut, and Cross-Document counters.</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="docs/assets/ui-evidence-inspector.png" alt="Dual-Pane PDF BBox Evidence Inspector" width="100%" />
      <br/><sub><strong>Dual-Pane Evidence Inspector:</strong> Side-by-side PDF.js viewport zooming directly onto Anchor A (DPR Vol-I) vs Anchor B (Schedule-B) conflicts.</sub>
    </td>
  </tr>
</table>

---

## 1. Dual-Gate Hybrid Neuro-Symbolic Architecture (v2.2)

```mermaid
flowchart TB
    subgraph Client["Layer 1 — Dual-Gate Workbench (GitHub Pages / Air-Gapped NIC)"]
        G1["Gate 1: Consultant Pre-Submission Linter<br/>Blocks CONFIRMED CRITICAL & NON_DIGITAL PDFs"]
        G2["Gate 2: NHAI Officer Appraisal UI<br/>Corridor Heatbar · Split PDF.js (HTTP 206) · Scrutiny Exports"]
    end

    subgraph Edge["Layer 2 — Hardened FastAPI Gateway & Async Queue"]
        AUTH["5-Role Register/Login RBAC + Startup Seed Users<br/>Admin · Lead · Reviewer · Consultant · Viewer<br/>ADMIN_INVITE_SECRET Gate · Brevo OTP Reset · HS256 JWT"]
        Q["HTTP 202 Async Queue + Semaphore(1) RAM Guard<br/>PostgreSQL Idempotent Auto-Migrator · gc.collect()"]
        OBJ["ObjectStore Abstraction (HTTP 206 Byte-Range)<br/>MinIO/S3 Prod · DB Blob Fallback (<15 MB PoC)"]
    end

    subgraph Engine["Layer 3 — Hybrid Neuro-Symbolic Engine (Zero-LLM Engineering Math)"]
        EXT["Stage 1–2A: Multi-Modal Extractors<br/>• H7 Vector-First Gate (>=80% digital text)<br/>• PyMuPDF BBox + pdfplumber (incl. 3-Col Table 10-1)<br/>• Dual-Pass Streaming Excel + Live Formula Error Audit<br/>• GIS KMZ/KML + Selective ROI Gemini Vision (ai_tainted=True)"]
        DOM["Stage 2B–3: Statutory Highway Rule Core<br/>• Track/Side Spatial Graph & Station Equations<br/>• Dual-Path Schedule-D Override (Tables + Demand Prose)<br/>• Pinned IRC:SP:84 / SP:87 / MoRTH SoR + Stratified MAD (N>=8) + TF-IDF"]
        GATE["Stage 4–5: Dual-Proof & Fingerprint Gate<br/>• ai_tainted=True -> Hard-Capped at POTENTIAL<br/>• SHA-256 Finding Fingerprints + evidence_hash NEEDS_RE_REVIEW<br/>• Anti-Fatigue Parent Rollup + 4-Tier NHAI Severity"]
        EXT --> DOM --> GATE
    end

    subgraph Data["Layer 4 — Sovereign Persistence (PostgreSQL 11-Table Evidence Graph)"]
        PG[("projects · documents · document_blobs · ingestion_jobs<br/>canonical_entities · chainage_segments · entity_links<br/>schedule_deviations · findings · boq_items · SHA-256 audit_events")]
    end

    Client <--> Edge
    Edge --> EXT
    GATE --> PG
    Edge <--> PG
```

### Statutory Rulebooks & Verification Stages

| Verification Module | Rule Pack / Source | Key Checks Enforced Deterministically |
| :--- | :--- | :--- |
| **Geometric & Cross-Section Compliance** | `backend/app/rules/irc_sp84_2019.json` &amp; `irc_sp87_2019.json` | 4-Lane &amp; 6-Lane horizontal short tangents (`< 3.0 m`), plain/rolling ruling gradient (`<= 3.3%` Cl. 2.9.5), paved shoulder width (`>= 1.50 m` Cl. 2.6.1), VUP vertical clearance (`>= 5.50 m` Cl. 2.10). |
| **BOQ Arithmetic &amp; Cost Intelligence** | `backend/app/rules/morth_sor_bands.json` | Line math (`Qty * Rate`), live Excel `#REF!` / `#DIV/0!` / `#N/A` formula trap, 3-col DPR Table 10-1 cost parser (excluding lump-sum abstracts `> Rs.1 Cr`), MoRTH 5th Rev SoR rate bands, Stratified MAD (`k=3.5, N>=8`), &amp; TF-IDF duplicate billing (`cosine >= 0.85`). |
| **Cross-Document &amp; Schedule Reconciliation** | `pipeline.py` &amp; `extractors.py` | 3-Way GIS KMZ &harr; Excel Curve Reports &harr; Schedule-B corridor end-station matching, TCS interval continuity (`MCW` / `SR`), Schedule-C annexure presence, and empty placeholder page trapping. |
| **Schedule-D Deviation Governance** | `schedule_deviations` table | Parses contractual speed/radius exceptions so sanctioned relaxation stretches (e.g., `80 km/h` curves) emit `ADVISORY | CONFIRMED` rather than false critical blockers. |

---

## 2. Eight-Point Adversarial Hardening Register (H1–H8)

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

## 3. 5-Role RBAC &amp; Pre-Seeded Reviewer Demo Credentials

On server startup (`seed_demo_users()` in `backend/app/main.py`), one verified demonstration account per RBAC tier is idempotently provisioned for hackathon evaluation. Public self-registration (`/api/auth/register`) defaults strictly to `CONSULTANT`; elevated roles (`REVIEWER`, `LEAD_ENGINEER`, `ADMIN`) require server-side verification against `ADMIN_INVITE_SECRET`, while password reset is secured via Brevo 6-digit Email OTP (`/api/auth/forgot-password/*`).

| Platform Role | Demo Email ID | Password | Enforced Server Permissions (`backend/app/auth.py`) |
| :--- | :--- | :--- | :--- |
| **Admin (HQ)** | `admin.demo@dprsentinel.in` | `NhaiDemo@2026` | Full platform control, project lifecycle, User Directory role assignment (`PATCH /api/admin/users/{id}/role`), Gate-2 officer sign-off, and email dispatch. |
| **Lead Engineer** | `lead.demo@dprsentinel.in` | `NhaiDemo@2026` | Create pinned highway packages, upload multi-modal DPR files, execute audit pipeline, Gate-2 sign-off, and send scrutiny briefs. |
| **DPR Reviewer** | `reviewer.demo@dprsentinel.in` | `NhaiDemo@2026` | Upload DPR revisions, execute cross-document scrutiny, inspect PDF bounding boxes, and record binding officer Approve / Reject decisions. |
| **Consultant** | `consultant.demo@dprsentinel.in` | `NhaiDemo@2026` | Create package drafts, run Gate-1 pre-submission linter, and inspect defects (**strictly blocked from Gate-2 NHAI officer sign-off**). |
| **Viewer (Read-Only)** | `viewer.demo@dprsentinel.in` | `NhaiDemo@2026` | Strictly read-only inspection across GIS corridor map, findings register, Evidence Inspector, BOQ waterfall, and PDF/Excel/CSV exports. |

---

## 4. Local &amp; Sovereign NIC MeghRaj On-Premise Deployment

### Run Locally (Development)
```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### Run Automated Regression Tests &amp; Evaluation Harness
```bash
pytest backend/tests/test_v55_architecture.py -v
python backend/tests/eval_harness.py
```

### Deploy 100% Sovereign On-Premise (`docker-compose.yml`)
```bash
docker compose up -d --build
```
Launches **PostgreSQL 16** (`dpr_sentinel`), **MinIO S3 ObjectStore** (`9000`/`9001`), **FastAPI Verification Engine** (`8000`), and **Nginx Static Intranet UI** (`8080`) with zero external data egress.

---

## 5. Repository Structure &amp; Module Inventory

```text
dpr-sentinel-v5/
├── index.html                        # Dual-Gate SPA Workbench (Leaflet GIS, PDF.js BBox, Chart.js, SheetJS)
├── docker-compose.yml                # Sovereign Postgres 16 + MinIO + FastAPI + Nginx stack
├── render.yaml                       # Production cloud deployment blueprint
├── docs/assets/                      # Brand shield emblem & compact UI preview captures
└── backend/
    ├── Dockerfile
    ├── requirements.txt
    ├── app/
    │   ├── main.py                   # FastAPI routes, RBAC enforcement, startup demo seeding, exports
    │   ├── pipeline.py               # 5-stage deterministic verification & canonical graph linker
    │   ├── extractors.py             # PyMuPDF, pdfplumber, OpenPyXL formula trap, KMZ, MAD & TF-IDF
    │   ├── auth.py                   # HS256 JWT, bcrypt, invite secret gate, Brevo OTP reset
    │   ├── models.py                 # 11-table Canonical Evidence Graph + Auth ORM models
    │   ├── db.py                     # SQLAlchemy engine & idempotent migrations
    │   ├── sample_generator.py       # Synthetic NH-44 multi-modal anomaly generator
    │   └── rules/                    # Pinned IRC:SP:84-2019, IRC:SP:87-2019 & MoRTH SoR JSON bands
    └── tests/
        ├── test_v55_architecture.py  # Architecture, RBAC, MAD guard & hash-chain regression suite
        └── eval_harness.py           # Ground-truth precision/recall benchmark runner
```

---

## 6. Hackathon Submission &amp; Confidentiality Notice

Built for **NHAI Innovation Hackathon 8.0** (`v5.5 / Architecture v2.2`). All synthetic benchmark assets (`NH-44`) are self-contained inside `backend/app/sample_generator.py` for open verification, while proprietary highway tender corridors execute strictly within isolated environments with cryptographic SHA-256 audit provenance.
