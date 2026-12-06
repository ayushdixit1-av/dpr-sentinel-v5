"""
DPR Sentinel v5.5 — Reproducible Evaluation Harness (Deliverable #4).

Evaluates deterministic extraction + reconciliation precision, recall, and F1
against either:
  1. The built-in synthetic NH-44 ground-truth manifest (default, safe for public CI), OR
  2. A local private NH-753B ground-truth manifest JSON (--manifest path/to/manifest.json).
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Set

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("DATABASE_URL", "sqlite:///./eval_harness_tmp.db")
os.environ.setdefault("DATABASE_URL_POOLED", "sqlite:///./eval_harness_tmp.db")

from app.db import SessionLocal, engine, run_idempotent_migrations
from app.extractors import extract_document_intelligence
from app.models import Document, Project
from app.pipeline import run_project_pipeline
from app.sample_generator import generate_sample_nh44_pdfs


DEFAULT_SYNTHETIC_EXPECTED_CATEGORIES: Set[str] = {
    "DPR ↔ Schedule",
    "DPR ↔ Drawing",
    "BOQ ↔ Drawing",
    "Schedule ↔ Schedule",
    "IRC/MoRTH Compliance",
    "BOQ Validation",
}


def compute_prf(predicted: Set[str], expected: Set[str]) -> Dict[str, float]:
    tp = len(predicted & expected)
    fp = len(predicted - expected)
    fn = len(expected - predicted)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def run_synthetic_eval() -> Dict[str, object]:
    run_idempotent_migrations(engine)
    db = SessionLocal()
    try:
        existing = db.query(Project).filter(Project.slug == "eval-nh44-tmp").first()
        if existing:
            db.delete(existing)
            db.commit()
        proj = Project(
            slug="eval-nh44-tmp",
            name="Eval Harness Synthetic NH-44",
            code_pack="IRC:SP:84-2019",
            state_code="IN",
            sor_year=2025,
            mode="EPC",
            is_sample=True,
        )
        db.add(proj)
        db.flush()

        for idx, (doc_type, version, fname, pdf_bytes) in enumerate(generate_sample_nh44_pdfs(), start=1):
            intel = extract_document_intelligence(pdf_bytes, fname, doc_type)
            db.add(Document(
                project_id=proj.id,
                doc_code=f"DOC-{idx:02d}",
                filename=fname,
                file_format="PDF",
                doc_type=doc_type,
                version=version,
                page_count=intel["page_count"],
                sha256=intel["sha256"],
                vector_text_pct=intel.get("vector_text_pct", 100.0),
                quality_gate=intel["quality_gate"],
                quality_note=intel["quality_note"],
                ocr_confidence=intel["ocr_confidence"],
                extracted_json=intel["extracted"],
            ))
        db.commit()
        run_project_pipeline(db, proj, actor="Eval Harness")
        db.refresh(proj)
        predicted = {f.category for f in proj.findings if f.category}
        metrics = compute_prf(predicted, DEFAULT_SYNTHETIC_EXPECTED_CATEGORIES)
        return {
            "dataset": "synthetic_nh44",
            "documents": len(proj.documents),
            "findings_emitted": len(proj.findings),
            "predicted_categories": sorted(predicted),
            "expected_categories": sorted(DEFAULT_SYNTHETIC_EXPECTED_CATEGORIES),
            **metrics,
        }
    finally:
        db.close()
        engine.dispose()
        tmp_db = Path("./eval_harness_tmp.db")
        if tmp_db.exists():
            tmp_db.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="DPR Sentinel v5.5 Evaluation Harness")
    parser.add_argument("--manifest", type=str, default=None, help="Optional private ground-truth manifest JSON")
    args = parser.parse_args()

    if args.manifest:
        data = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        metrics = compute_prf(set(data.get("predicted_rules", [])), set(data.get("expected_rules", [])))
        print(json.dumps({"dataset": args.manifest, **metrics}, indent=2))
    else:
        res = run_synthetic_eval()
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
