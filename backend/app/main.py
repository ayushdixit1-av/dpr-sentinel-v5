import asyncio
import csv
import gc
import io
import os
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .auth import (
    ROLE_LABELS,
    VALID_ROLES,
    build_audit_summary_email_html,
    build_otp_email_html,
    create_access_token,
    format_actor,
    generate_otp,
    get_optional_user,
    hash_otp,
    hash_password,
    require_roles,
    send_brevo_email,
    serialize_user,
    verify_password,
)
from .db import SessionLocal, engine, get_db, run_idempotent_migrations
from .extractors import extract_document_intelligence, fmt_chainage
from .models import (
    AuditEvent,
    BoqItem,
    CanonicalEntity,
    Document,
    DocumentBlob,
    Finding,
    IngestionJob,
    Project,
    ScheduleDeviation,
    User,
    OtpToken,
)
from .pipeline import append_audit_event, run_project_pipeline
from .sample_generator import generate_sample_nh44_pdfs

app = FastAPI(
    title="DPR Sentinel v5.5 API",
    version="5.5.0",
    description="Dual-Gate Hybrid Neuro-Symbolic Engineering Document Intelligence, Cross-Modal Reconciliation (PDF/Excel/KMZ/CAD), Declarative IRC/MoRTH/SoR Validation, Locked 5-Role Register/Login RBAC.",
)

# CORS: Allow Vercel production frontend (+ GitHub Pages fallback & local dev); configurable via ALLOWED_ORIGINS env var
_raw_origins = (os.getenv("ALLOWED_ORIGINS") or "https://dpr-sentinel-v5.vercel.app,https://ayushdixit1-av.github.io,http://localhost:8000,http://localhost:5173,http://127.0.0.1:8000").strip()
_allowed_origins = ["*"] if _raw_origins == "*" else [o.strip() for o in _raw_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_origin_regex=r"https://[a-zA-Z0-9-]+\.vercel\.app",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Accept-Ranges", "Content-Range", "Content-Length", "Content-Disposition"],
)

# Semaphore(1) RAM Guard: serializes heavy PDF/Excel parsing so Render Free 512 MB stays <= 180 MB peak
INGESTION_SEMAPHORE = asyncio.Semaphore(1)

SUPPORTED_EXTENSIONS = {".pdf", ".xlsx", ".csv", ".kmz", ".kml", ".zip"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _get_rss_mb() -> float:
    try:
        import resource
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
    except Exception:
        return 0.0


DEMO_SEED_USERS = [
    ("admin.demo@dprsentinel.in", "HQ Admin (Demo)", "ADMIN", "NhaiDemo@2026"),
    ("lead.demo@dprsentinel.in", "Lead Engineer (Demo)", "LEAD_ENGINEER", "NhaiDemo@2026"),
    ("reviewer.demo@dprsentinel.in", "DPR Reviewer (Demo)", "REVIEWER", "NhaiDemo@2026"),
    ("consultant.demo@dprsentinel.in", "DPR Consultant (Demo)", "CONSULTANT", "NhaiDemo@2026"),
    ("viewer.demo@dprsentinel.in", "Read-Only Viewer (Demo)", "VIEWER", "NhaiDemo@2026"),
]


def seed_demo_users() -> None:
    db = SessionLocal()
    try:
        for email, full_name, role, pwd in DEMO_SEED_USERS:
            if not db.query(User).filter(User.email == email).first():
                db.add(User(
                    email=email,
                    full_name=full_name,
                    password_hash=hash_password(pwd),
                    role=role,
                    is_verified=True,
                ))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


@app.on_event("startup")
def on_startup():
    run_idempotent_migrations(engine)
    seed_demo_users()


# ==================== SCHEMAS ====================
class PasswordRegisterPayload(BaseModel):
    email: str
    full_name: str
    password: str
    role: str = "CONSULTANT"  # ADMIN | LEAD_ENGINEER | REVIEWER | CONSULTANT | VIEWER
    admin_invite_secret: Optional[str] = None


class PasswordLoginPayload(BaseModel):
    email: str
    password: str


class ForgotPasswordOtpRequest(BaseModel):
    email: str


class ForgotPasswordResetPayload(BaseModel):
    email: str
    otp: str
    new_password: str


class RegisterOtpRequest(BaseModel):
    email: str
    full_name: str
    role: str = "REVIEWER"  # ADMIN | LEAD_ENGINEER | REVIEWER | CONSULTANT | VIEWER


class LoginOtpRequest(BaseModel):
    email: str


class OtpVerifyPayload(BaseModel):
    email: str
    otp: str
    mode: str = "login"  # register | login (NO recovery)


class LegacyOtpRequest(BaseModel):
    email: str
    full_name: str = ""
    role: str = "REVIEWER"
    mode: str = "login"  # register | login


class RoleUpdatePayload(BaseModel):
    role: str


class ProjectCreate(BaseModel):
    name: str
    code_pack: str = "IRC:SP:84-2019"
    morth_rev: str = "MoRTH 5th Rev"
    state_code: str = "GJ"
    sor_year: int = 2025
    circular_cutoff_date: str = "2025-03-31"
    terrain_class: str = "plain_rolling"
    mode: str = "HAM"
    revision: str = "Rev R1"
    is_private: bool = False


class DecisionRequest(BaseModel):
    action: str  # APPROVED | REJECTED | MODIFIED
    comment: str = ""
    override_value: Optional[str] = None


class EmailSummaryRequest(BaseModel):
    recipient_email: str


# ==================== HELPERS ====================
NHAI_OFFICER_ROLES = {"ADMIN", "LEAD_ENGINEER", "REVIEWER"}
MAX_ZIP_MEMBERS = 25
MAX_MEMBER_UNCOMPRESSED_BYTES = 35 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 80 * 1024 * 1024


def _safe_cell(val):
    """Neutralize CSV/Excel formula injection (OWASP) while preserving numeric types."""
    if not isinstance(val, str):
        return val
    if val and val[0] in ("=", "@", "\t", "\r"):
        return "'" + val
    if len(val) >= 2 and val[0] in ("+", "-") and not (val[1].isdigit() or val[1] == "."):
        return "'" + val
    return val


def _can_read_project(project: Project, user: Optional[User]) -> bool:
    if not project.is_private or project.is_sample:
        return True
    if user is None:
        return False
    if user.role in NHAI_OFFICER_ROLES:
        return True
    # Consultants & Viewers may only view private projects they created themselves
    return project.created_by_user_id is not None and project.created_by_user_id == user.id


def _check_project_read_access(project: Project, user: Optional[User]) -> None:
    if not _can_read_project(project, user):
        if user is None:
            raise HTTPException(
                status_code=401,
                detail="This project is confidential. Log in to access private DPR findings or files.",
            )
        raise HTTPException(
            status_code=403,
            detail="Access denied: Confidential workspace is restricted to NHAI appraisal officers and its creator.",
        )


def _infer_doc_type(filename: str, fallback: str) -> str:
    fl = filename.lower()
    if fl.endswith((".kmz", ".kml")):
        return "GIS"
    if fl.endswith((".xlsx", ".csv")):
        return "BOQ" if "boq" in fl or "cost" in fl or "estimate" in fl else "ALIGNMENT"
    if "schedule" in fl:
        return "SCHEDULE"
    if "boq" in fl or "estimate" in fl:
        return "BOQ"
    if any(k in fl for k in ("gad", "drawing", "plan", "profile", "furniture", "tcs")):
        return "DRAWING"
    return (fallback or "DPR").upper()


def _content_type_for(filename: str) -> str:
    fl = filename.lower()
    if fl.endswith(".pdf"):
        return "application/pdf"
    if fl.endswith(".xlsx"):
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if fl.endswith(".csv"):
        return "text/csv"
    if fl.endswith(".kmz"):
        return "application/vnd.google-earth.kmz"
    if fl.endswith(".kml"):
        return "application/vnd.google-earth.kml+xml"
    return "application/octet-stream"


def serialize_project_detail(db: Session, project: Project) -> dict:
    docs = db.query(Document).filter(Document.project_id == project.id).order_by(Document.id.desc()).all()
    findings = db.query(Finding).filter(Finding.project_id == project.id).order_by(Finding.id.asc()).all()
    boqs = db.query(BoqItem).filter(BoqItem.project_id == project.id).order_by(BoqItem.id.asc()).all()
    audits = db.query(AuditEvent).filter(AuditEvent.project_id == project.id).order_by(AuditEvent.id.desc()).limit(100).all()
    jobs = db.query(IngestionJob).filter(IngestionJob.project_id == project.id).order_by(IngestionJob.id.desc()).limit(15).all()
    entities = db.query(CanonicalEntity).filter(CanonicalEntity.project_id == project.id).all()
    deviations = db.query(ScheduleDeviation).filter(ScheduleDeviation.project_id == project.id).all()

    # Live Corridor Chainage Bounds (from entities, findings, and documents — zero hardcoding!)
    ch_vals: List[float] = []
    for f in findings:
        if f.chainage_m is not None:
            ch_vals.append(f.chainage_m)
    for e in entities:
        if e.chainage_start_m is not None:
            ch_vals.append(e.chainage_start_m)
        if e.chainage_end_m is not None:
            ch_vals.append(e.chainage_end_m)
    for d in docs:
        ext = d.extracted_json or {}
        for key in ("start_m", "end_m", "hcr_start_m", "hcr_end_m", "vcr_start_m", "vcr_end_m", "design_chainage_min", "design_chainage_max"):
            v = ext.get(key)
            if isinstance(v, (int, float)):
                ch_vals.append(float(v))
        dr = ext.get("declared_design_range")
        if isinstance(dr, list) and len(dr) >= 2:
            ch_vals.extend([float(dr[0]), float(dr[1])])

    corridor_min = min(ch_vals) if ch_vals else 0.0
    corridor_max = max(ch_vals) if ch_vals else 45200.0
    if corridor_max <= corridor_min:
        corridor_max = corridor_min + 1000.0

    # Live Severity & Evidence Gate Counts
    sev_counts = {"CRITICAL": 0, "MAJOR": 0, "MINOR": 0, "ADVISORY": 0}
    cls_counts = {"CONFIRMED": 0, "POTENTIAL": 0, "UNABLE_TO_VALIDATE": 0}
    dec_counts = {"PENDING": 0, "APPROVED": 0, "REJECTED": 0, "MODIFIED": 0, "NEEDS_RE_REVIEW": 0}
    ai_tainted_count = 0
    for f in findings:
        sev_counts[f.severity or "MAJOR"] = sev_counts.get(f.severity or "MAJOR", 0) + 1
        cls_counts[f.classification or "CONFIRMED"] = cls_counts.get(f.classification or "CONFIRMED", 0) + 1
        dec_counts[f.decision or "PENDING"] = dec_counts.get(f.decision or "PENDING", 0) + 1
        if f.ai_tainted:
            ai_tainted_count += 1

    # Real Revision Diff derived directly from Neon PostgreSQL findings + versions (zero hardcoded arrays!)
    rev_diff = {
        "openCriticalMajor": [
            {"id": f.code, "entity": f.entity_label, "severity": f.severity, "note": f.summary[:120], "decision": f.decision}
            for f in findings if f.severity in ("CRITICAL", "MAJOR") and f.decision in ("PENDING", "NEEDS_RE_REVIEW")
        ],
        "needsReReview": [
            {"id": f.code, "entity": f.entity_label, "severity": f.severity, "note": "Underlying evidence_hash mutated after prior sign-off", "decision": f.decision}
            for f in findings if f.decision == "NEEDS_RE_REVIEW"
        ],
        "signedOff": [
            {"id": f.code, "entity": f.entity_label, "severity": f.severity, "note": f.override_value or f"Officer marked {f.decision}", "decision": f.decision}
            for f in findings if f.decision in ("APPROVED", "REJECTED", "MODIFIED")
        ],
    }

    gis_track = []
    for d in docs:
        ext = d.extracted_json or {}
        st = ext.get("sampled_track")
        if isinstance(st, list) and st:
            gis_track = [p for p in st if p.get("lat") is not None and p.get("lon") is not None]
            if gis_track:
                break

    # Provide synthetic NH-44 corridor polyline for the public sandbox so Leaflet GIS Map renders immediately
    if not gis_track and project.is_sample:
        gis_track = [
            {"name": "Km 0+000", "chainage_m": 0.0, "lat": 27.1767, "lon": 78.0081},
            {"name": "Km 7+500", "chainage_m": 7500.0, "lat": 27.1180, "lon": 77.9890},
            {"name": "Km 14+200", "chainage_m": 14200.0, "lat": 27.0620, "lon": 77.9685},
            {"name": "Km 22+800", "chainage_m": 22800.0, "lat": 26.9895, "lon": 77.9470},
            {"name": "Km 30+500", "chainage_m": 30500.0, "lat": 26.9240, "lon": 77.9255},
            {"name": "Km 38+000", "chainage_m": 38000.0, "lat": 26.8610, "lon": 77.9060},
            {"name": "Km 45+200", "chainage_m": 45200.0, "lat": 26.7995, "lon": 77.8890},
        ]

    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name,
        "codePack": project.irc_pack_version or project.code_pack,
        "morth": project.morth_rev,
        "stateCode": project.state_code or "GJ",
        "sorYear": project.sor_year or 2025,
        "circularCutoff": project.circular_cutoff_date or "2025-03-31",
        "terrainClass": project.terrain_class or "plain_rolling",
        "mode": project.mode,
        "revision": project.revision,
        "isSample": project.is_sample,
        "isPrivate": bool(project.is_private),
        "gate1Status": project.gate1_status or "PENDING",
        "corridorBounds": {
            "minM": round(corridor_min, 1),
            "maxM": round(corridor_max, 1),
            "minLabel": fmt_chainage(corridor_min),
            "maxLabel": fmt_chainage(corridor_max),
            "lengthKm": round((corridor_max - corridor_min) / 1000.0, 3),
        },
        "gisTrack": gis_track,
        "telemetry": {
            "severityCounts": sev_counts,
            "classificationCounts": cls_counts,
            "decisionCounts": dec_counts,
            "aiTaintedFindings": ai_tainted_count,
            "canonicalEntities": len(entities),
            "scheduleDDeviations": len(deviations),
            "totalDocuments": len(docs),
            "vectorCompliantDocs": sum(1 for d in docs if d.quality_gate != "NON_DIGITAL_SUBMISSION"),
        },
        "revisionDiff": rev_diff,
        "jobs": [
            {
                "id": j.id,
                "filename": j.filename,
                "status": j.status,
                "progressPct": j.progress_pct,
                "peakRssMb": j.peak_rss_mb,
                "durationMs": j.duration_ms,
                "errorMsg": j.error_msg,
            }
            for j in jobs
        ],
        "documents": [
            {
                "id": d.id,
                "docCode": d.doc_code,
                "name": d.filename,
                "fileFormat": d.file_format or "PDF",
                "type": d.doc_type,
                "version": d.version,
                "pages": d.page_count,
                "vectorPct": d.vector_text_pct if d.vector_text_pct is not None else 100.0,
                "gate": d.quality_gate,
                "gateNote": d.quality_note,
                "ocr": f"{d.ocr_confidence:.1f}%" if d.ocr_confidence else "—",
                "sha": f"{d.sha256[:6]}…{d.sha256[-4:]}",
            }
            for d in docs
        ],
        "findings": [
            {
                "dbId": f.id,
                "id": f.code,
                "fingerprint": f.fingerprint or "",
                "evidenceHash": f.evidence_hash or "",
                "aiTainted": bool(f.ai_tainted),
                "entityId": f.entity_id,
                "entityLabel": f.entity_label,
                "category": f.category,
                "severity": f.severity or "MAJOR",
                "classification": f.classification,
                "confidence": f.confidence,
                "decision": f.decision,
                "overrideValue": f.override_value,
                "chainageM": f.chainage_m,
                "chainageLabel": fmt_chainage(f.chainage_m) if f.chainage_m is not None else None,
                "codeClause": f.code_clause or "",
                "suggestedAction": f.suggested_action or "",
                "groupedCount": f.grouped_count or 1,
                "childItems": f.child_items_json or [],
                "summary": f.summary,
                "leftDoc": f.left_doc_json,
                "rightDoc": f.right_doc_json,
                "norm": f.norm_json,
            }
            for f in findings
        ],
        "boqItems": [
            {
                "id": b.id,
                "item": b.item_no,
                "desc": b.description,
                "workCategory": b.work_category or "GENERAL",
                "unit": b.unit,
                "qty": b.qty,
                "rate": b.rate,
                "stated": b.stated_amount,
                "computed": b.computed_amount,
                "formulaStr": b.formula_str,
                "isHardcodedOverride": bool(b.is_hardcoded_override),
                "sorBandStatus": b.sor_band_status or "NOT_CHECKED",
                "madZScore": b.mad_z_score,
                "tfidfDupeOf": b.tfidf_dupe_of,
                "status": b.status,
                "note": b.note,
                "pageNo": b.page_no,
                "findingId": b.finding_code,
            }
            for b in boqs
        ],
        "auditLog": [
            {
                "id": a.id,
                "time": a.created_at.strftime("%Y-%m-%d %H:%M") if a.created_at else "",
                "user": a.actor,
                "role": a.role or "SYSTEM",
                "findingId": a.finding_code,
                "fingerprint": a.finding_fingerprint or "",
                "action": a.action,
                "note": a.note,
                "prevHash": (a.prev_event_hash or "GENESIS")[:10],
                "eventHash": (a.event_hash or "")[:12],
            }
            for a in audits
        ],
    }


# ==================== HEALTH ====================
@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    brevo_configured = bool((os.getenv("BREVO_API_KEY") or "").strip() and (os.getenv("BREVO_SENDER_EMAIL") or "").strip())
    gemini_configured = bool((os.getenv("GEMINI_API_KEY") or "").strip())
    return {
        "status": "ok",
        "service": "DPR Sentinel v5.5 (Architecture v2.2)",
        "database": "connected",
        "brevoConfigured": brevo_configured,
        "geminiVisionConfigured": gemini_configured,
        "authFlows": ["register_password", "login_password", "forgot_password_otp"],
        "projects": db.query(Project).count(),
        "users": db.query(User).count(),
    }


# ==================== PASSWORD-FIRST AUTH + OTP ONLY ON FORGOT PASSWORD ====================
@app.post("/api/auth/register")
def register_with_password(payload: PasswordRegisterPayload, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="This email is already registered. Please switch to Log In.")

    full_name = payload.full_name.strip()
    if len(full_name) < 2:
        raise HTTPException(status_code=400, detail="Please enter your full name (at least 2 characters).")

    password = payload.password or ""
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")
    if len(password) > 128:
        raise HTTPException(status_code=400, detail="Password must be 128 characters or fewer.")

    role = (payload.role or "CONSULTANT").strip().upper()
    if role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Choose from: {', '.join(sorted(VALID_ROLES))}")
    if role in {"ADMIN", "LEAD_ENGINEER", "REVIEWER"}:
        invite_secret = (os.getenv("ADMIN_INVITE_SECRET") or "").strip()
        is_sqlite_dev = "sqlite" in (os.getenv("DATABASE_URL") or "").lower()
        if invite_secret:
            if (payload.admin_invite_secret or "").strip() != invite_secret:
                raise HTTPException(status_code=403, detail=f"{role} registration requires a valid Officer/Admin Invite Secret.")
        elif not is_sqlite_dev:
            raise HTTPException(status_code=403, detail=f"Public {role} self-registration is disabled. Contact an existing Admin.")

    now = datetime.now(timezone.utc)
    user = User(
        email=email,
        full_name=full_name,
        password_hash=hash_password(password),
        role=role,
        is_verified=True,
        last_login_at=now,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return {
        "accessToken": create_access_token(user),
        "tokenType": "bearer",
        "user": serialize_user(user),
    }


@app.post("/api/auth/login")
def login_with_password(payload: PasswordLoginPayload, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(status_code=404, detail="No account found for this email. Please Register first.")

    if not user.password_hash:
        raise HTTPException(
            status_code=400,
            detail="No password is set for this account yet. Click 'Forgot password?' to set one via Email OTP.",
        )

    if not verify_password(payload.password or "", user.password_hash):
        raise HTTPException(
            status_code=401,
            detail="Incorrect password. Please try again or use 'Forgot password?' to reset via Email OTP.",
        )

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    return {
        "accessToken": create_access_token(user),
        "tokenType": "bearer",
        "user": serialize_user(user),
    }


@app.post("/api/auth/forgot-password/request-otp")
async def forgot_password_request_otp(payload: ForgotPasswordOtpRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    existing = db.query(User).filter(User.email == email).first()
    if not existing:
        raise HTTPException(status_code=404, detail="No account found for this email. Please Register first.")

    # Server-side 30-second rate limit per email to prevent OTP spam
    recent = (
        db.query(OtpToken)
        .filter(OtpToken.email == email, OtpToken.auth_mode == "reset", OtpToken.used == False)
        .order_by(OtpToken.id.desc())
        .first()
    )
    if recent and recent.created_at:
        created = recent.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - created).total_seconds()
        if elapsed < 30:
            wait = max(1, int(30 - elapsed))
            raise HTTPException(status_code=429, detail=f"Please wait {wait}s before requesting another reset OTP.")

    return await _issue_otp(db, email=email, full_name=existing.full_name, role=existing.role, auth_mode="reset")


@app.post("/api/auth/forgot-password/reset")
def forgot_password_reset(payload: ForgotPasswordResetPayload, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    otp = (payload.otp or "").strip()
    new_password = payload.new_password or ""

    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if len(otp) != 6 or not otp.isdigit():
        raise HTTPException(status_code=400, detail="Enter the 6-digit numeric OTP sent to your email.")
    if len(new_password) < 8:
        raise HTTPException(status_code=400, detail="New password must be at least 8 characters long.")
    if len(new_password) > 128:
        raise HTTPException(status_code=400, detail="New password must be 128 characters or fewer.")

    token_row = (
        db.query(OtpToken)
        .filter(OtpToken.email == email, OtpToken.used == False, OtpToken.auth_mode == "reset")
        .order_by(OtpToken.id.desc())
        .first()
    )
    if not token_row:
        raise HTTPException(status_code=400, detail="No active password-reset OTP found. Request a new code.")

    now = datetime.now(timezone.utc)
    exp = token_row.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if now > exp:
        token_row.used = True
        db.commit()
        raise HTTPException(status_code=400, detail="Reset OTP has expired. Please request a fresh code.")

    if token_row.attempts >= 5:
        token_row.used = True
        db.commit()
        raise HTTPException(status_code=429, detail="Too many incorrect attempts. Request a new reset OTP.")

    if token_row.otp_hash != hash_otp(email, otp):
        token_row.attempts += 1
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid 6-digit OTP. Please check your email and retry.")

    user = db.query(User).filter(User.email == email).first()
    if not user:
        token_row.used = True
        db.commit()
        raise HTTPException(status_code=404, detail="Account not found. Please Register first.")

    token_row.used = True
    user.password_hash = hash_password(new_password)
    user.is_verified = True
    user.last_login_at = now
    db.commit()
    db.refresh(user)
    return {
        "accessToken": create_access_token(user),
        "tokenType": "bearer",
        "user": serialize_user(user),
        "message": "Password updated successfully.",
    }


# ==================== BREVO EMAIL OTP ENGINE ====================
async def _issue_otp(db: Session, email: str, full_name: str, role: str, auth_mode: str) -> dict:
    otp = generate_otp()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    db.query(OtpToken).filter(OtpToken.email == email, OtpToken.used == False).update({"used": True})
    db.add(OtpToken(
        email=email,
        auth_mode=auth_mode,
        requested_name=full_name,
        requested_role=role,
        otp_hash=hash_otp(email, otp),
        attempts=0,
        used=False,
        expires_at=expires_at,
    ))
    db.commit()

    html = build_otp_email_html(otp=otp, role=role, recipient_name=full_name, mode=auth_mode)
    if auth_mode == "reset":
        subject = f"DPR Sentinel v5.5 — Password Reset OTP ({otp})"
    elif auth_mode == "register":
        subject = f"DPR Sentinel v5.5 — Complete Registration ({otp})"
    else:
        subject = f"DPR Sentinel v5.5 — Your Login Code ({otp})"
    delivery = await send_brevo_email(to_email=email, to_name=full_name, subject=subject, html_content=html)
    if delivery.get("sent"):
        return {
            "status": "sent",
            "provider": "brevo",
            "mode": auth_mode,
            "email": email,
            "role": role,
            "roleLabel": ROLE_LABELS[role],
            "expiresInMinutes": 10,
            "message": f"6-digit verification code sent to {email} via Brevo.",
        }

    # Sandbox OTP fallback ONLY when Brevo env vars are not yet configured in Render
    return {
        "status": "sandbox",
        "provider": "brevo_unconfigured",
        "mode": auth_mode,
        "email": email,
        "role": role,
        "roleLabel": ROLE_LABELS[role],
        "sandboxOtp": otp,
        "expiresInMinutes": 10,
        "message": "Brevo API key not configured yet — use the sandbox OTP below, or add BREVO_API_KEY + BREVO_SENDER_EMAIL in Render.",
    }


@app.post("/api/auth/register/request-otp")
async def register_request_otp(payload: RegisterOtpRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="This email is already registered. Please switch to Login.")

    role = payload.role.strip().upper()
    if role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Choose from: {', '.join(sorted(VALID_ROLES))}")

    full_name = payload.full_name.strip()
    if len(full_name) < 2:
        raise HTTPException(status_code=400, detail="Please enter your full name to register.")

    return await _issue_otp(db, email=email, full_name=full_name, role=role, auth_mode="register")


@app.post("/api/auth/login/request-otp")
async def login_request_otp(payload: LoginOtpRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    existing = db.query(User).filter(User.email == email).first()
    if not existing:
        raise HTTPException(status_code=404, detail="No account found for this email. Please Register first.")

    # Strictly uses existing.role — NEVER allows role override or recovery on Login!
    return await _issue_otp(db, email=email, full_name=existing.full_name, role=existing.role, auth_mode="login")


@app.post("/api/auth/request-otp")
async def request_otp_router(payload: LegacyOtpRequest, db: Session = Depends(get_db)):
    mode = (payload.mode or "login").strip().lower()
    if mode == "register":
        return await register_request_otp(
            RegisterOtpRequest(email=payload.email, full_name=payload.full_name or payload.email.split("@")[0].title(), role=payload.role),
            db=db,
        )
    return await login_request_otp(LoginOtpRequest(email=payload.email), db=db)


def _verify_otp_core(payload: OtpVerifyPayload, db: Session, forced_mode: Optional[str] = None) -> dict:
    email = payload.email.strip().lower()
    otp = payload.otp.strip()
    mode = (forced_mode or payload.mode or "login").strip().lower()
    if mode not in ("register", "login"):
        raise HTTPException(status_code=400, detail="Only 'register' and 'login' authentication modes are supported.")
    if len(otp) != 6 or not otp.isdigit():
        raise HTTPException(status_code=400, detail="Enter the 6-digit numeric verification code.")

    token_row = (
        db.query(OtpToken)
        .filter(OtpToken.email == email, OtpToken.used == False, OtpToken.auth_mode == mode)
        .order_by(OtpToken.id.desc())
        .first()
    )
    if not token_row:
        raise HTTPException(status_code=400, detail=f"No active {mode} OTP found for this email. Request a new code.")

    now = datetime.now(timezone.utc)
    exp = token_row.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if now > exp:
        token_row.used = True
        db.commit()
        raise HTTPException(status_code=400, detail="OTP has expired. Please request a fresh code.")

    if token_row.attempts >= 5:
        token_row.used = True
        db.commit()
        raise HTTPException(status_code=429, detail="Too many failed attempts. Request a new OTP.")

    if token_row.otp_hash != hash_otp(email, otp):
        token_row.attempts += 1
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid 6-digit code. Please check your email and retry.")

    token_row.used = True
    user = db.query(User).filter(User.email == email).first()

    if mode == "register":
        if user:
            db.commit()
            raise HTTPException(status_code=409, detail="Account already exists. Please use Login.")
        user = User(
            email=email,
            full_name=token_row.requested_name or email.split("@")[0].title(),
            role=token_row.requested_role if token_row.requested_role in VALID_ROLES else "VIEWER",
            is_verified=True,
            last_login_at=now,
        )
        db.add(user)
    else:
        # LOGIN: strictly verifies existing user and NEVER overwrites user.role (closes RBAC self-promotion!)
        if not user:
            db.commit()
            raise HTTPException(status_code=404, detail="Account not found. Please Register first.")
        user.is_verified = True
        user.last_login_at = now

    db.commit()
    db.refresh(user)
    return {
        "accessToken": create_access_token(user),
        "tokenType": "bearer",
        "user": serialize_user(user),
    }


@app.post("/api/auth/register/verify-otp")
def register_verify_otp(payload: OtpVerifyPayload, db: Session = Depends(get_db)):
    return _verify_otp_core(payload, db, forced_mode="register")


@app.post("/api/auth/login/verify-otp")
def login_verify_otp(payload: OtpVerifyPayload, db: Session = Depends(get_db)):
    return _verify_otp_core(payload, db, forced_mode="login")


@app.post("/api/auth/verify-otp")
def verify_email_otp(payload: OtpVerifyPayload, db: Session = Depends(get_db)):
    return _verify_otp_core(payload, db)


@app.get("/api/auth/me")
def get_me(user: Optional[User] = Depends(get_optional_user)):
    if not user:
        return {"authenticated": False, "user": None}
    return {"authenticated": True, "user": serialize_user(user)}


# ==================== ADMIN RBAC MANAGEMENT (ADMIN ONLY) ====================
@app.get("/api/admin/users")
def list_users(admin: User = Depends(require_roles({"ADMIN"})), db: Session = Depends(get_db)):
    users = db.query(User).order_by(User.id.desc()).all()
    return [serialize_user(u) for u in users]


@app.patch("/api/admin/users/{user_id}/role")
def update_user_role(
    user_id: int,
    payload: RoleUpdatePayload,
    admin: User = Depends(require_roles({"ADMIN"})),
    db: Session = Depends(get_db),
):
    new_role = payload.role.strip().upper()
    if new_role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role: {new_role}")
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    if target.id == admin.id and new_role != "ADMIN":
        raise HTTPException(status_code=400, detail="HQ Admins cannot demote their own account.")
    old_role = target.role
    target.role = new_role
    first_proj = db.query(Project).order_by(Project.id.asc()).first()
    if first_proj:
        append_audit_event(
            db,
            project_id=first_proj.id,
            finding_code="RBAC",
            actor=format_actor(admin),
            role=admin.role,
            action="ROLE_CHANGED",
            note=f"Updated {target.email} role from {old_role} to {new_role}.",
        )
    db.commit()
    db.refresh(target)
    return {"message": f"Updated {target.email} role from {old_role} to {new_role}.", "user": serialize_user(target)}


# ==================== PROJECTS ====================
@app.get("/api/projects")
def list_projects(user: Optional[User] = Depends(get_optional_user), db: Session = Depends(get_db)):
    q = db.query(Project).order_by(Project.id.desc())
    projects = q.all()
    visible = [p for p in projects if _can_read_project(p, user)]
    return [
        {
            "id": p.id,
            "slug": p.slug,
            "name": p.name,
            "codePack": p.irc_pack_version or p.code_pack,
            "morth": p.morth_rev,
            "stateCode": p.state_code or "GJ",
            "sorYear": p.sor_year or 2025,
            "mode": p.mode,
            "revision": p.revision,
            "isSample": p.is_sample,
            "isPrivate": bool(p.is_private),
            "gate1Status": p.gate1_status or "PENDING",
        }
        for p in visible
    ]


@app.post("/api/projects")
def create_project(
    payload: ProjectCreate,
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER", "CONSULTANT"})),
    db: Session = Depends(get_db),
):
    base_slug = re.sub(r"[^a-z0-9]+", "-", payload.name.lower()).strip("-")[:50] or "project"
    slug = base_slug
    idx = 1
    while db.query(Project).filter(Project.slug == slug).first():
        slug = f"{base_slug}-{idx}"
        idx += 1

    proj = Project(
        slug=slug,
        name=payload.name,
        code_pack=payload.code_pack,
        irc_pack_version=payload.code_pack,
        morth_rev=payload.morth_rev,
        state_code=(payload.state_code or "GJ").upper()[:16],
        sor_year=payload.sor_year or 2025,
        circular_cutoff_date=payload.circular_cutoff_date or "2025-03-31",
        terrain_class=payload.terrain_class or "plain_rolling",
        mode=payload.mode,
        revision=payload.revision,
        is_sample=False,
        is_private=bool(payload.is_private),
        created_by_user_id=user.id,
        gate1_status="PENDING",
    )
    db.add(proj)
    db.flush()
    append_audit_event(
        db,
        project_id=proj.id,
        finding_code="PROJECT",
        actor=format_actor(user),
        role=user.role,
        action="INGESTED",
        note=f"Created project '{proj.name}' pinned to ({proj.state_code}:{proj.sor_year} SoR, {proj.irc_pack_version}, cutoff {proj.circular_cutoff_date}, {proj.mode}).",
    )
    db.commit()
    db.refresh(proj)
    return serialize_project_detail(db, proj)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: int, admin: User = Depends(require_roles({"ADMIN"})), db: Session = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    name = proj.name
    db.delete(proj)
    db.commit()
    return {"deleted": True, "name": name}


@app.post("/api/projects/seed-sample")
def seed_sample_project(
    force_reset: bool = False,
    user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    existing = db.query(Project).filter(Project.slug == "nh44-sample-package").first()
    if existing and not force_reset:
        # Ensure upgraded v5.5 fields exist on existing sample findings
        has_fp = db.query(Finding).filter(Finding.project_id == existing.id, Finding.fingerprint != None).first()
        if not has_fp:
            run_project_pipeline(db, existing, actor="DPR Sentinel v5.5 Auto-Upgrade")
            db.refresh(existing)
        return serialize_project_detail(db, existing)

    if force_reset:
        if not user or user.role not in {"ADMIN", "LEAD_ENGINEER", "REVIEWER"}:
            raise HTTPException(status_code=403, detail="RBAC Forbidden: Log in as Admin, Lead Engineer, or DPR Reviewer to reset sample data.")
        if existing:
            db.delete(existing)
            db.commit()

    proj = Project(
        slug="nh44-sample-package",
        name="NH-44 4-Laning Package III (Km 0+000 to Km 45+200 · Public Synthetic Sandbox)",
        code_pack="IRC:SP:84-2019",
        irc_pack_version="IRC:SP:84-2019",
        morth_rev="MoRTH 5th Rev",
        state_code="IN",
        sor_year=2025,
        circular_cutoff_date="2025-03-31",
        terrain_class="plain_rolling",
        mode="EPC",
        revision="Rev R1",
        is_sample=True,
        is_private=False,
    )
    db.add(proj)
    db.flush()

    sample_pdfs = generate_sample_nh44_pdfs()
    for idx, (doc_type, version, filename, pdf_bytes) in enumerate(sample_pdfs, start=1):
        intel = extract_document_intelligence(pdf_bytes, filename, doc_type)
        doc_row = Document(
            project_id=proj.id,
            doc_code=f"DOC-{idx:02d}",
            filename=filename,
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
        )
        db.add(doc_row)
        db.flush()
        db.add(DocumentBlob(document_id=doc_row.id, content_type="application/pdf", size_bytes=len(pdf_bytes), data=pdf_bytes))

    actor = format_actor(user) if user else "DPR Sentinel v5.5 Sample Seeder"
    append_audit_event(
        db,
        project_id=proj.id,
        finding_code="SAMPLE-R1",
        actor=actor,
        role=user.role if user else "SYSTEM",
        action="INGESTED",
        note="Seeded 5 synthetic NH-44 PDFs (zero confidential NH-753B data published) in Neon PostgreSQL.",
    )
    db.commit()
    run_project_pipeline(db, proj, actor=actor, actor_role=user.role if user else "SYSTEM")
    db.refresh(proj)
    return serialize_project_detail(db, proj)


@app.get("/api/projects/{project_id}")
def get_project_detail(
    project_id: int,
    user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    _check_project_read_access(proj, user)
    return serialize_project_detail(db, proj)


# ==================== ASYNC MULTI-MODAL INGESTION (HTTP 202 + Semaphore(1) RAM GUARD) ====================
async def _process_ingestion_job(
    job_id: int,
    project_id: int,
    items: List[Tuple[str, str, bytes]],
    version: str,
    actor: str,
    actor_role: str,
) -> None:
    async with INGESTION_SEMAPHORE:
        t0 = time.time()
        db = SessionLocal()
        try:
            job = db.query(IngestionJob).filter(IngestionJob.id == job_id).first()
            proj = db.query(Project).filter(Project.id == project_id).first()
            if not job or not proj:
                return
            job.status = "EXTRACTING"
            job.progress_pct = 15
            job.updated_at = datetime.now(timezone.utc)
            db.commit()

            total = max(len(items), 1)
            last_doc_id = None
            for idx, (fname, dtype, raw_bytes) in enumerate(items, start=1):
                intel = await asyncio.to_thread(extract_document_intelligence, raw_bytes, fname, dtype)
                doc_count = db.query(Document).filter(Document.project_id == proj.id).count()
                doc_row = Document(
                    project_id=proj.id,
                    doc_code=f"DOC-{doc_count + 1:02d}",
                    filename=fname,
                    file_format=intel.get("file_format", "PDF"),
                    doc_type=dtype,
                    version=version,
                    page_count=intel["page_count"],
                    sha256=intel["sha256"],
                    vector_text_pct=intel.get("vector_text_pct", 100.0),
                    quality_gate=intel["quality_gate"],
                    quality_note=intel["quality_note"],
                    ocr_confidence=intel["ocr_confidence"],
                    extracted_json=intel["extracted"],
                )
                db.add(doc_row)
                db.flush()
                last_doc_id = doc_row.id

                # PoC ObjectStore fallback: persist blobs <= 15 MB in Neon
                if len(raw_bytes) <= 15 * 1024 * 1024:
                    db.add(DocumentBlob(
                        document_id=doc_row.id,
                        content_type=_content_type_for(fname),
                        size_bytes=len(raw_bytes),
                        data=raw_bytes,
                    ))

                append_audit_event(
                    db,
                    project_id=proj.id,
                    finding_code=doc_row.doc_code,
                    actor=actor,
                    role=actor_role,
                    action="REJECTED" if intel["quality_gate"] in ("FAIL", "NON_DIGITAL_SUBMISSION") else "INGESTED",
                    note=f"Ingested {fname} ({intel.get('file_format','PDF')} · {dtype}) · Gate {intel['quality_gate']}: {intel['quality_note']}",
                )
                job.progress_pct = min(75, int(15 + (idx / total) * 60))
                job.document_id = last_doc_id
                job.updated_at = datetime.now(timezone.utc)
                db.commit()
                gc.collect()

            job.status = "RECONCILING"
            job.progress_pct = 85
            job.updated_at = datetime.now(timezone.utc)
            db.commit()

            run_project_pipeline(db, proj, actor=actor, actor_role=actor_role)

            job.status = "READY"
            job.progress_pct = 100
            job.peak_rss_mb = _get_rss_mb()
            job.duration_ms = int((time.time() - t0) * 1000)
            job.updated_at = datetime.now(timezone.utc)
            db.commit()
        except Exception as exc:
            job = db.query(IngestionJob).filter(IngestionJob.id == job_id).first()
            if job:
                job.status = "FAILED"
                job.error_msg = str(exc)[:400]
                job.duration_ms = int((time.time() - t0) * 1000)
                job.updated_at = datetime.now(timezone.utc)
                db.commit()
        finally:
            db.close()
            gc.collect()


@app.post("/api/projects/{project_id}/documents")
async def upload_document(
    project_id: int,
    background_tasks: BackgroundTasks,
    doc_type: str = Form("SCHEDULE"),
    version: str = Form("v1.0"),
    sync: bool = Query(default=False),
    file: UploadFile = File(...),
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER", "REVIEWER", "CONSULTANT"})),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")

    fname = file.filename or "upload.pdf"
    ext = os.path.splitext(fname.lower())[1]
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Supported: .pdf, .xlsx, .csv, .kmz, .kml, .zip",
        )

    raw_bytes = await file.read()
    if len(raw_bytes) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty (0 bytes).")
    if len(raw_bytes) > 35 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Upload exceeds 35 MB PoC limit.")

    # Unpack .zip bundles with strict ZIP-bomb member & uncompressed-size guards
    items: List[Tuple[str, str, bytes]] = []
    if ext == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                total_uncompressed = 0
                for info in sorted(zf.infolist(), key=lambda x: x.filename):
                    member = info.filename
                    if info.is_dir() or member.endswith("/") or "__MACOSX" in member:
                        continue
                    bname = os.path.basename(member)
                    mext = os.path.splitext(bname.lower())[1]
                    if mext not in (".pdf", ".xlsx", ".csv", ".kmz", ".kml"):
                        continue
                    if len(items) >= MAX_ZIP_MEMBERS:
                        raise HTTPException(status_code=400, detail=f"ZIP archive exceeds maximum {MAX_ZIP_MEMBERS} supported files.")
                    if info.file_size > MAX_MEMBER_UNCOMPRESSED_BYTES:
                        raise HTTPException(status_code=413, detail=f"ZIP member '{bname}' exceeds 35 MB uncompressed limit.")
                    total_uncompressed += info.file_size
                    if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
                        raise HTTPException(status_code=413, detail="ZIP archive exceeds 80 MB total uncompressed safety limit.")
                    mbytes = zf.read(info)
                    if mbytes:
                        items.append((bname, _infer_doc_type(bname, doc_type), mbytes))
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid ZIP archive: {exc}")
        if not items:
            raise HTTPException(status_code=400, detail="ZIP archive contained no supported .pdf/.xlsx/.csv/.kmz files.")
    else:
        items.append((fname, _infer_doc_type(fname, doc_type), raw_bytes))

    actor = format_actor(user)
    job = IngestionJob(
        project_id=proj.id,
        filename=f"{fname} ({len(items)} files)" if len(items) > 1 else fname,
        status="QUEUED",
        progress_pct=5,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    if sync:
        await _process_ingestion_job(job.id, proj.id, items, version, actor, user.role)
        db.expire_all()
        proj = db.query(Project).filter(Project.id == project_id).first()
        return serialize_project_detail(db, proj)

    background_tasks.add_task(_process_ingestion_job, job.id, proj.id, items, version, actor, user.role)
    return JSONResponse(
        status_code=202,
        content={
            "status": "QUEUED",
            "jobId": job.id,
            "projectId": proj.id,
            "filesQueued": len(items),
            "filename": job.filename,
            "message": f"Queued {len(items)} file(s) behind Semaphore(1) RAM Guard. Poll /api/jobs/{job.id} for live progress.",
        },
    )


@app.get("/api/jobs/{job_id}")
def get_job_status(
    job_id: int,
    user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    job = db.query(IngestionJob).filter(IngestionJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    proj = db.query(Project).filter(Project.id == job.project_id).first()
    if proj:
        _check_project_read_access(proj, user)
    return {
        "jobId": job.id,
        "projectId": job.project_id,
        "filename": job.filename,
        "status": job.status,
        "progressPct": job.progress_pct,
        "peakRssMb": job.peak_rss_mb,
        "durationMs": job.duration_ms,
        "errorMsg": job.error_msg,
        "gate1Status": proj.gate1_status if proj else "PENDING",
    }


@app.post("/api/projects/{project_id}/run")
def trigger_pipeline(
    project_id: int,
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER", "REVIEWER", "CONSULTANT"})),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    summary = run_project_pipeline(db, proj, actor=format_actor(user), actor_role=user.role)
    db.refresh(proj)
    return {"summary": summary, "project": serialize_project_detail(db, proj)}


# ==================== HTTP 206 PARTIAL CONTENT BYTE-RANGE STREAMING ====================
@app.get("/api/documents/{document_id}/file")
def get_document_file(
    document_id: int,
    range_header: Optional[str] = Header(default=None, alias="Range"),
    user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    proj = db.query(Project).filter(Project.id == doc.project_id).first()
    if proj:
        _check_project_read_access(proj, user)

    blob = db.query(DocumentBlob).filter(DocumentBlob.document_id == document_id).first()
    if not blob:
        raise HTTPException(status_code=404, detail="Document binary not persisted in PoC store (>15 MB requires S3/MinIO ObjectStore).")

    data = blob.data
    total_len = len(data)
    media_type = blob.content_type or "application/pdf"

    if range_header and range_header.startswith("bytes="):
        try:
            spec = range_header.replace("bytes=", "").split(",")[0].strip()
            s_part, e_part = spec.split("-", 1)
            start = int(s_part) if s_part else 0
            end = int(e_part) if e_part else total_len - 1
            start = max(0, min(start, total_len - 1))
            end = max(start, min(end, total_len - 1))
            chunk = data[start : end + 1]
            return Response(
                content=chunk,
                status_code=206,
                media_type=media_type,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{end}/{total_len}",
                    "Content-Length": str(len(chunk)),
                    "Cache-Control": "private, max-age=1800",
                },
            )
        except Exception:
            pass

    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Length": str(total_len),
            "Cache-Control": "private, max-age=1800",
        },
    )


# ==================== GATE-2 OFFICER SIGN-OFF (CONSULTANT STRICTLY BLOCKED!) ====================
@app.post("/api/findings/{finding_db_id}/decision")
def decide_finding(
    finding_db_id: int,
    payload: DecisionRequest,
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER", "REVIEWER"})),
    db: Session = Depends(get_db),
):
    finding = db.query(Finding).filter(Finding.id == finding_db_id).first()
    if not finding:
        raise HTTPException(status_code=404, detail="Finding not found")

    action = payload.action.upper()
    if action not in {"APPROVED", "REJECTED", "MODIFIED"}:
        raise HTTPException(status_code=400, detail="Invalid decision action.")

    finding.decision = action
    if payload.override_value:
        finding.override_value = payload.override_value

    note = payload.comment.strip() or f"Marked {action} via Gate-2 NHAI Officer Appraisal Workbench."
    if payload.override_value:
        note = f"[Override: {payload.override_value}] {note}"

    append_audit_event(
        db,
        project_id=finding.project_id,
        finding_code=finding.code,
        finding_fingerprint=finding.fingerprint,
        actor=format_actor(user),
        role=user.role,
        action=action,
        note=note,
    )
    db.commit()
    proj = db.query(Project).filter(Project.id == finding.project_id).first()
    return serialize_project_detail(db, proj)


# ==================== BREVO EMAIL AUDIT BRIEF (ADMIN / LEAD ENGINEER) ====================
@app.post("/api/projects/{project_id}/email-summary")
async def email_project_summary(
    project_id: int,
    payload: EmailSummaryRequest,
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER"})),
    db: Session = Depends(get_db),
):
    recipient = payload.recipient_email.strip().lower()
    if not EMAIL_RE.match(recipient):
        raise HTTPException(status_code=400, detail="Enter a valid recipient email address.")

    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")

    detail = serialize_project_detail(db, proj)
    actor = format_actor(user)
    html = build_audit_summary_email_html(
        project_name=proj.name,
        code_pack=f"{detail['codePack']} · {detail['morth']} · SoR {detail['stateCode']}:{detail['sorYear']}",
        findings=detail["findings"],
        sender_actor=actor,
        gate1_status=detail["gate1Status"],
    )
    delivery = await send_brevo_email(
        to_email=recipient,
        to_name=recipient.split("@")[0],
        subject=f"DPR Sentinel v5.5 Scrutiny Brief — {proj.name}",
        html_content=html,
    )
    if not delivery.get("sent"):
        raise HTTPException(status_code=400, detail=str(delivery.get("reason")))

    append_audit_event(
        db,
        project_id=proj.id,
        finding_code="EMAIL",
        actor=actor,
        role=user.role,
        action="EMAIL_SENT",
        note=f"Sent traceable NHAI Scrutiny Brief ({len(detail['findings'])} findings) via Brevo to {recipient}.",
    )
    db.commit()
    return {"sent": True, "recipient": recipient, "messageId": delivery.get("messageId")}


# ==================== OFFICIAL NHAI SCRUTINY REGISTER EXPORTS ====================
@app.get("/api/projects/{project_id}/export.csv")
def export_csv(
    project_id: int,
    user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    _check_project_read_access(proj, user)
    findings = db.query(Finding).filter(Finding.project_id == proj.id).order_by(Finding.id.asc()).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Finding_ID", "Severity", "Evidence_Gate", "AI_Tainted", "Entity", "Chainage",
        "Category", "IRC_MoRTH_Clause", "Summary", "Suggested_Compliance_Action",
        "Left_Anchor", "Right_Anchor", "Officer_Decision", "Override", "Fingerprint", "Evidence_Hash",
    ])
    for f in findings:
        ld = f.left_doc_json or {}
        rd = f.right_doc_json or {}
        writer.writerow([
            _safe_cell(v) for v in (
                f.code, f.severity or "MAJOR", f.classification, "YES" if f.ai_tainted else "NO",
                f.entity_label, fmt_chainage(f.chainage_m) if f.chainage_m is not None else "Corridor-Wide",
                f.category, f.code_clause or "", f.summary, f.suggested_action or "",
                f"{ld.get('title', '')} ({ld.get('meta', '')})",
                f"{rd.get('title', '')} ({rd.get('meta', '')})",
                f.decision, f.override_value or "", f.fingerprint or "", f.evidence_hash or "",
            )
        ])

    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="NHAI_Scrutiny_{proj.slug}.csv"'},
    )


@app.get("/api/projects/{project_id}/export.xlsx")
def export_xlsx(
    project_id: int,
    user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    _check_project_read_access(proj, user)
    data = serialize_project_detail(db, proj)

    wb = Workbook()
    ws_f = wb.active
    ws_f.title = "NHAI Scrutiny Register"
    ws_f.append([
        "Finding ID", "Severity", "Evidence Gate", "AI Tainted", "Grouped Count", "Entity",
        "Chainage", "Category", "IRC / MoRTH Clause", "Observation Summary",
        "Suggested Compliance Action", "Left Evidence Anchor", "Right Evidence Anchor",
        "Officer Decision", "Override", "Fingerprint", "Evidence Hash",
    ])
    for f in data["findings"]:
        ld = f.get("leftDoc") or {}
        rd = f.get("rightDoc") or {}
        ws_f.append([
            _safe_cell(v) for v in (
                f["id"], f["severity"], f["classification"], "YES" if f["aiTainted"] else "NO",
                f["groupedCount"], f["entityLabel"], f["chainageLabel"] or "Corridor-Wide",
                f["category"], f["codeClause"], f["summary"], f["suggestedAction"],
                f"{ld.get('title','')} ({ld.get('meta','')})",
                f"{rd.get('title','')} ({rd.get('meta','')})",
                f["decision"], f["overrideValue"] or "", f["fingerprint"], f["evidenceHash"],
            )
        ])

    ws_b = wb.create_sheet("BOQ Audit")
    ws_b.append(["Item No", "Description", "Category", "Unit", "Qty", "Rate (INR)", "Stated (INR)", "Computed (INR)", "SoR Band", "MAD Z", "Status", "Note"])
    for b in data["boqItems"]:
        ws_b.append([_safe_cell(v) for v in (b["item"], b["desc"], b["workCategory"], b["unit"], b["qty"], b["rate"], b["stated"], b["computed"], b["sorBandStatus"], b["madZScore"] or "", b["status"], b["note"])])

    ws_a = wb.create_sheet("Hash-Chained Audit Trail")
    ws_a.append(["Timestamp", "Actor", "Role", "Reference", "Action", "Justification", "Prev Hash", "Event Hash"])
    for a in data["auditLog"]:
        ws_a.append([_safe_cell(v) for v in (a["time"], a["user"], a["role"], a["findingId"], a["action"], a["note"], a["prevHash"], a["eventHash"])])

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return StreamingResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="NHAI_Scrutiny_{proj.slug}.xlsx"'},
    )
