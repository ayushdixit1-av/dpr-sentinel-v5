# DPR Sentinel v5.0 — Engineering Document Intelligence & Reconciliation Platform

Full-stack **NHAI Hackathon 8.0** platform combining a minimalist GitHub Pages frontend (`PDF.js` bounding-box viewer) with a **FastAPI + Neon PostgreSQL + PyMuPDF/pdfplumber** deterministic verification backend deployed on **Render**.

## Live Demo
* **Frontend (GitHub Pages):** https://ayushdixit1-av.github.io/dpr-sentinel-v5/
* **Backend API (Render Blueprint):** `render.yaml` included for 1-click deployment

## Features
- **One-Click Sample Data (`Load Sample NHAI Data`):** Generates 5 real NHAI PDFs (`DPR`, `Schedule B`, `GAD Drawings`, `BOQ`, `Schedule C`), stores them persistently in Neon PostgreSQL, and runs the real 5-stage deterministic pipeline.
- **Real PDF Upload & Stage 1 Quality Gate:** Upload any DPR, Schedule, Drawing, or BOQ `.pdf` to verify integrity, blank pages, DPI warnings, and SHA-256 versioning.
- **Stages 2–5 Deterministic Engine:** SI unit & chainage normalisation, hierarchical entity matching, cross-document reconciliation (`DPR ↔ Schedule`, `DPR ↔ Drawing`, `BOQ ↔ Drawing`, `Schedule ↔ Schedule`), `IRC:SP:84/87` compliance checks, zero-LLM BOQ arithmetic & duplicate checks, and Evidence Sufficiency classification (`Confirmed` / `Potential` / `Unable to Validate`).
- **Real `PDF.js` Split-Screen Bounding-Box Viewer & Audit Trail:** Renders uploaded PDF pages directly from Neon PostgreSQL with highlighted bounding boxes, live Evidence Graph SVG, RBAC engineer sign-off (`Approve` / `Reject` / `Modify`), printable PDF reports, and Excel (`.xlsx`) / CSV exports.

## Deploy Backend to Render (2 Minutes)
1. Go to [Render Dashboard](https://dashboard.render.com/) → **New +** → **Blueprint** and connect `ayushdixit1-av/dpr-sentinel-v5`.
2. Render automatically detects `render.yaml` (`dpr-sentinel-v5-api`).
3. Set the secret environment variables in Render (never commit credentials to Git):
   - `DATABASE_URL` — your Neon direct Postgres connection string
   - `DATABASE_URL_POOLED` — your Neon pooled Postgres connection string
4. Click **Apply** and wait for `/api/health` to turn green.
5. Open https://ayushdixit1-av.github.io/dpr-sentinel-v5/ — it automatically connects to `https://dpr-sentinel-v5-api.onrender.com` (or click the **Demo / Neon Live** pill in the top-left sidebar to enter any custom Render URL, or pass `?api=https://your-service.onrender.com`).

## Run Locally
```bash
cd backend
pip install -r requirements.txt
cp .env.example .env   # add your Neon DATABASE_URL
uvicorn app.main:app --reload --port 8000
```
Then open `index.html` via any local static server (e.g. `python -m http.server 5500`) — it automatically connects to `http://localhost:8000`.
