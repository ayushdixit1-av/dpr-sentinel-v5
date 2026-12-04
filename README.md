# DPR Sentinel v5.0 — Engineering Document Intelligence & Reconciliation Platform

Interactive web prototype for **NHAI Hackathon 8.0** demonstrating cross-document engineering reconciliation, deterministic IRC/MoRTH compliance validation, BOQ cost verification, and Evidence Graph traceability.

## Live Demo
👉 **https://ayushdixit1-av.github.io/dpr-sentinel-v5/**

## Key Prototype Features
- **Stage 1 — Document Quality Gate & Ingestion Registry:** Simulates vector/scanned PDF integrity, DPI warnings, missing-page detection, SHA-256 version locking, and a live 5-stage Celery pipeline simulator.
- **Stage 2 & 3 — Cross-Document Reconciliation Matrix:** Reconciles `DPR ↔ Schedule`, `DPR ↔ Drawing`, `BOQ ↔ Drawing`, and `Schedule ↔ Schedule` using SI unit normalisation and hierarchical entity resolution.
- **Stage 4 — IRC/MoRTH & BOQ Verification:** Deterministic clause checks (`IRC:SP:84-2019`, `IRC:SP:87-2019`, `MoRTH 5th Rev`) plus zero-LLM BOQ arithmetic, drawing-quantity variance, and duplicate line-item checks.
- **Stage 5 & 6 — Split-Screen Evidence Viewer & Engineer-in-the-Loop Audit Trail:** Side-by-side bounding-box evidence anchors, live Evidence Graph SVG, RBAC role switcher (`Lead Engineer`, `Reviewer`, `Read-Only Viewer`), Approve/Reject/Modify sign-off workflow, Revision Diff (`R0 → R1`), golden-dataset benchmark metrics, printable PDF report preview, and live CSV audit export.
