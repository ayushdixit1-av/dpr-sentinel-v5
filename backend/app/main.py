import csv
import io
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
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
    require_roles,
    send_brevo_email,
    serialize_user,
)
from .db import Base, engine, get_db
from .models import AuditEvent, BoqItem, Document, DocumentBlob, Finding, OtpToken, Project, User
from .pipeline import extract_pdf_intelligence, run_project_pipeline
from .sample_generator import generate_sample_nh44_pdfs

app = FastAPI(
    title="DPR Sentinel v5.0 API",
    version="5.1.0",
    description="Engineering Document Intelligence, Cross-Document Reconciliation, IRC/MoRTH & BOQ Verification with Brevo Email OTP + JWT RBAC.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    Base.metadata.create_all(bind=engine)


# ==================== SCHEMAS ====================
class OtpRequestPayload(BaseModel):
    email: str
    full_name: str = ""
    role: str = "REVIEWER"  # ADMIN | LEAD_ENGINEER | REVIEWER | VIEWER


class OtpVerifyPayload(BaseModel):
    email: str
    otp: str


class RoleUpdatePayload(BaseModel):
    role: str


class ProjectCreate(BaseModel):
    name: str
    code_pack: str = "IRC:SP:84-2019"
    morth_rev: str = "MoRTH 5th Rev"
    mode: str = "EPC"
    revision: str = "Rev R0"


class DecisionRequest(BaseModel):
    action: str  # APPROVED | REJECTED | MODIFIED
    comment: str = ""
    override_value: Optional[str] = None


class EmailSummaryRequest(BaseModel):
    recipient_email: str


# ==================== SERIALIZERS ====================
def serialize_project_detail(db: Session, project: Project) -> dict:
    docs = (
        db.query(Document)
        .filter(Document.project_id == project.id)
        .order_by(Document.id.desc())
        .all()
    )
    findings = (
        db.query(Finding)
        .filter(Finding.project_id == project.id)
        .order_by(Finding.id.asc())
        .all()
    )
    boqs = (
        db.query(BoqItem)
        .filter(BoqItem.project_id == project.id)
        .order_by(BoqItem.id.asc())
        .all()
    )
    audits = (
        db.query(AuditEvent)
        .filter(AuditEvent.project_id == project.id)
        .order_by(AuditEvent.id.desc())
        .limit(80)
        .all()
    )

    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name,
        "codePack": project.code_pack,
        "morth": project.morth_rev,
        "mode": project.mode,
        "revision": project.revision,
        "isSample": project.is_sample,
        "documents": [
            {
                "id": d.id,
                "docCode": d.doc_code,
                "name": d.filename,
                "type": d.doc_type,
                "version": d.version,
                "pages": d.page_count,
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
                "entityId": f.entity_id,
                "entityLabel": f.entity_label,
                "category": f.category,
                "classification": f.classification,
                "confidence": f.confidence,
                "decision": f.decision,
                "overrideValue": f.override_value,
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
                "unit": b.unit,
                "qty": b.qty,
                "rate": b.rate,
                "stated": b.stated_amount,
                "computed": b.computed_amount,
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
                "findingId": a.finding_code,
                "action": a.action,
                "note": a.note,
            }
            for a in audits
        ],
    }


# ==================== HEALTH ====================
@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    brevo_configured = bool((os.getenv("BREVO_API_KEY") or "").strip() and (os.getenv("BREVO_SENDER_EMAIL") or "").strip())
    return {
        "status": "ok",
        "service": "DPR Sentinel v5.0",
        "database": "connected",
        "brevoConfigured": brevo_configured,
        "projects": db.query(Project).count(),
        "users": db.query(User).count(),
    }


# ==================== BREVO EMAIL OTP AUTH & JWT ====================
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@app.post("/api/auth/request-otp")
async def request_email_otp(payload: OtpRequestPayload, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    role = payload.role.strip().upper()
    if role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Choose from: {', '.join(sorted(VALID_ROLES))}")

    display_name = payload.full_name.strip() or email.split("@")[0].replace(".", " ").title()
    otp = generate_otp()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)

    # Invalidate older unused OTPs for this email
    db.query(OtpToken).filter(OtpToken.email == email, OtpToken.used == False).update({"used": True})
    db.add(OtpToken(
        email=email,
        requested_name=display_name,
        requested_role=role,
        otp_hash=hash_otp(email, otp),
        attempts=0,
        used=False,
        expires_at=expires_at,
    ))
    db.commit()

    html = build_otp_email_html(otp=otp, role=role, recipient_name=display_name)
    delivery = await send_brevo_email(
        to_email=email,
        to_name=display_name,
        subject=f"DPR Sentinel v5.0 — Your Sign-In Code ({otp})",
        html_content=html,
    )

    if delivery.get("sent"):
        return {
            "status": "sent",
            "provider": "brevo",
            "email": email,
            "role": role,
            "roleLabel": ROLE_LABELS[role],
            "expiresInMinutes": 10,
            "message": f"6-digit verification code sent to {email} via Brevo.",
        }

    # Graceful sandbox response only when BREVO_API_KEY / BREVO_SENDER_EMAIL are not configured yet
    return {
        "status": "sandbox",
        "provider": "brevo_unconfigured",
        "email": email,
        "role": role,
        "roleLabel": ROLE_LABELS[role],
        "sandboxOtp": otp,
        "expiresInMinutes": 10,
        "message": "Brevo API key not set in Render yet — use the sandbox OTP below, or add BREVO_API_KEY + BREVO_SENDER_EMAIL in Render for real inbox delivery.",
    }


@app.post("/api/auth/verify-otp")
def verify_email_otp(payload: OtpVerifyPayload, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    otp = payload.otp.strip()
    if len(otp) != 6 or not otp.isdigit():
        raise HTTPException(status_code=400, detail="Enter the 6-digit numeric verification code.")

    token_row = (
        db.query(OtpToken)
        .filter(OtpToken.email == email, OtpToken.used == False)
        .order_by(OtpToken.id.desc())
        .first()
    )
    if not token_row:
        raise HTTPException(status_code=400, detail="No active OTP found for this email. Request a new code.")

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
        raise HTTPException(status_code=429, detail="Too many failed attempts. Please request a new code.")

    if token_row.otp_hash != hash_otp(email, otp):
        token_row.attempts += 1
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid 6-digit code. Please check your email and retry.")

    token_row.used = True
    user = db.query(User).filter(User.email == email).first()
    if not user:
        user = User(
            email=email,
            full_name=token_row.requested_name or email.split("@")[0].title(),
            role=token_row.requested_role,
            is_verified=True,
            last_login_at=now,
        )
        db.add(user)
    else:
        if token_row.requested_name:
            user.full_name = token_row.requested_name
        # Allow switching role via email OTP verification during hackathon/testing
        user.role = token_row.requested_role
        user.is_verified = True
        user.last_login_at = now

    db.commit()
    db.refresh(user)

    access_token = create_access_token(user)
    return {
        "accessToken": access_token,
        "tokenType": "bearer",
        "user": serialize_user(user),
    }


@app.get("/api/auth/me")
def get_me(user: Optional[User] = Depends(get_optional_user)):
    if not user:
        return {"authenticated": False, "user": None}
    return {"authenticated": True, "user": serialize_user(user)}


# ==================== ADMIN RBAC MANAGEMENT (ADMIN ONLY) ====================
@app.get("/api/admin/users")
def list_users(
    admin: User = Depends(require_roles({"ADMIN"})),
    db: Session = Depends(get_db),
):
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
    old_role = target.role
    target.role = new_role
    db.commit()
    db.refresh(target)
    return {
        "message": f"Updated {target.email} role from {old_role} to {new_role}.",
        "user": serialize_user(target),
    }


# ==================== PROJECTS ====================
@app.get("/api/projects")
def list_projects(db: Session = Depends(get_db)):
    projects = db.query(Project).order_by(Project.id.desc()).all()
    return [
        {
            "id": p.id,
            "slug": p.slug,
            "name": p.name,
            "codePack": p.code_pack,
            "morth": p.morth_rev,
            "mode": p.mode,
            "revision": p.revision,
            "isSample": p.is_sample,
        }
        for p in projects
    ]


@app.post("/api/projects")
def create_project(
    payload: ProjectCreate,
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER"})),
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
        morth_rev=payload.morth_rev,
        mode=payload.mode,
        revision=payload.revision,
        is_sample=False,
    )
    db.add(proj)
    db.flush()
    db.add(AuditEvent(
        project_id=proj.id,
        finding_code="PROJECT",
        actor=format_actor(user),
        action="INGESTED",
        note=f"Created project '{proj.name}' ({proj.code_pack}, {proj.mode}).",
    ))
    db.commit()
    db.refresh(proj)
    return serialize_project_detail(db, proj)


@app.delete("/api/projects/{project_id}")
def delete_project(
    project_id: int,
    admin: User = Depends(require_roles({"ADMIN"})),
    db: Session = Depends(get_db),
):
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
        return serialize_project_detail(db, existing)

    if force_reset:
        if not user or user.role not in {"ADMIN", "LEAD_ENGINEER", "REVIEWER"}:
            raise HTTPException(
                status_code=403,
                detail="RBAC Forbidden: Sign in as Admin, Lead Engineer, or DPR Reviewer to reset sample project data.",
            )

    if existing and force_reset:
        db.delete(existing)
        db.commit()

    proj = Project(
        slug="nh44-sample-package",
        name="NH-44 4-Laning Package III (Km 0+000 to Km 45+200)",
        code_pack="IRC:SP:84-2019",
        morth_rev="MoRTH 5th Rev",
        mode="EPC",
        revision="Rev R1",
        is_sample=True,
    )
    db.add(proj)
    db.flush()

    sample_pdfs = generate_sample_nh44_pdfs()
    for idx, (doc_type, version, filename, pdf_bytes) in enumerate(sample_pdfs, start=1):
        intel = extract_pdf_intelligence(pdf_bytes, filename, doc_type)
        doc_row = Document(
            project_id=proj.id,
            doc_code=f"DOC-{idx:02d}",
            filename=filename,
            doc_type=doc_type,
            version=version,
            page_count=intel["page_count"],
            sha256=intel["sha256"],
            quality_gate=intel["quality_gate"],
            quality_note=intel["quality_note"],
            ocr_confidence=intel["ocr_confidence"],
            extracted_json=intel["extracted"],
        )
        db.add(doc_row)
        db.flush()
        db.add(DocumentBlob(
            document_id=doc_row.id,
            content_type="application/pdf",
            size_bytes=len(pdf_bytes),
            data=pdf_bytes,
        ))

    actor = format_actor(user) if user else "DPR Sentinel Sample Seeder"
    db.add(AuditEvent(
        project_id=proj.id,
        finding_code="SAMPLE-R1",
        actor=actor,
        action="INGESTED",
        note="Generated 5 real NHAI sample PDFs (DPR, Schedule B, GAD Drawings, BOQ, Schedule C) and persisted blobs in Neon PostgreSQL.",
    ))
    db.commit()

    run_project_pipeline(db, proj, actor=actor)
    db.refresh(proj)
    return serialize_project_detail(db, proj)


@app.get("/api/projects/{project_id}")
def get_project_detail(project_id: int, db: Session = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return serialize_project_detail(db, proj)


# ==================== DOCUMENTS & PIPELINE (ADMIN / LEAD / REVIEWER) ====================
@app.post("/api/projects/{project_id}/documents")
async def upload_document(
    project_id: int,
    doc_type: str = Form(...),
    version: str = Form("v1.0"),
    file: UploadFile = File(...),
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER", "REVIEWER"})),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    pdf_bytes = await file.read()
    if len(pdf_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="PDF exceeds 25 MB upload limit.")

    actor = format_actor(user)
    intel = extract_pdf_intelligence(pdf_bytes, file.filename, doc_type.upper())
    doc_count = db.query(Document).filter(Document.project_id == proj.id).count()
    doc_row = Document(
        project_id=proj.id,
        doc_code=f"DOC-{doc_count + 1:02d}",
        filename=file.filename,
        doc_type=doc_type.upper(),
        version=version,
        page_count=intel["page_count"],
        sha256=intel["sha256"],
        quality_gate=intel["quality_gate"],
        quality_note=intel["quality_note"],
        ocr_confidence=intel["ocr_confidence"],
        extracted_json=intel["extracted"],
    )
    db.add(doc_row)
    db.flush()
    db.add(DocumentBlob(
        document_id=doc_row.id,
        content_type="application/pdf",
        size_bytes=len(pdf_bytes),
        data=pdf_bytes,
    ))
    db.add(AuditEvent(
        project_id=proj.id,
        finding_code=doc_row.doc_code,
        actor=actor,
        action="REJECTED" if intel["quality_gate"] == "FAIL" else "INGESTED",
        note=f"Uploaded {file.filename} ({doc_type.upper()}) · Quality Gate {intel['quality_gate']}: {intel['quality_note']}",
    ))
    db.commit()

    if intel["quality_gate"] != "FAIL":
        run_project_pipeline(db, proj, actor=actor)

    db.refresh(proj)
    return serialize_project_detail(db, proj)


@app.post("/api/projects/{project_id}/run")
def trigger_pipeline(
    project_id: int,
    user: User = Depends(require_roles({"ADMIN", "LEAD_ENGINEER", "REVIEWER"})),
    db: Session = Depends(get_db),
):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    summary = run_project_pipeline(db, proj, actor=format_actor(user))
    db.refresh(proj)
    return {"summary": summary, "project": serialize_project_detail(db, proj)}


@app.get("/api/documents/{document_id}/file")
def get_document_pdf(document_id: int, db: Session = Depends(get_db)):
    blob = db.query(DocumentBlob).filter(DocumentBlob.document_id == document_id).first()
    if not blob:
        raise HTTPException(status_code=404, detail="Document PDF blob not found")
    return Response(
        content=blob.data,
        media_type=blob.content_type or "application/pdf",
        headers={"Cache-Control": "public, max-age=3600"},
    )


# ==================== ENGINEER SIGN-OFF (ADMIN / LEAD / REVIEWER) ====================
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

    note = payload.comment.strip() or f"Marked {action} via Engineer Review Workspace."
    if payload.override_value:
        note = f"[Override: {payload.override_value}] {note}"

    db.add(AuditEvent(
        project_id=finding.project_id,
        finding_code=finding.code,
        actor=format_actor(user),
        action=action,
        note=note,
    ))
    db.commit()
    proj = db.query(Project).filter(Project.id == finding.project_id).first()
    return serialize_project_detail(db, proj)


# ==================== BREVO EMAIL AUDIT REPORT (ADMIN / LEAD ENGINEER) ====================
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
        code_pack=f"{proj.code_pack} · {proj.morth_rev}",
        findings=detail["findings"],
        sender_actor=actor,
    )
    delivery = await send_brevo_email(
        to_email=recipient,
        to_name=recipient.split("@")[0],
        subject=f"DPR Sentinel v5.0 Verification Brief — {proj.name}",
        html_content=html,
    )
    if not delivery.get("sent"):
        raise HTTPException(status_code=400, detail=str(delivery.get("reason")))

    db.add(AuditEvent(
        project_id=proj.id,
        finding_code="EMAIL",
        actor=actor,
        action="EMAIL_SENT",
        note=f"Sent traceable verification brief ({len(detail['findings'])} findings) via Brevo to {recipient}.",
    ))
    db.commit()
    return {"sent": True, "recipient": recipient, "messageId": delivery.get("messageId")}


# ==================== EXPORTS ====================
@app.get("/api/projects/{project_id}/export.csv")
def export_csv(project_id: int, db: Session = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    findings = db.query(Finding).filter(Finding.project_id == proj.id).order_by(Finding.id.asc()).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Finding_ID", "Entity", "Category", "Classification", "Confidence", "Decision", "Override", "Summary", "Left_Anchor", "Right_Anchor", "Rule"])
    for f in findings:
        ld = f.left_doc_json or {}
        rd = f.right_doc_json or {}
        nm = f.norm_json or {}
        writer.writerow([
            f.code, f.entity_label, f.category, f.classification, f.confidence,
            f.decision, f.override_value or "", f.summary,
            f"{ld.get('title', '')} ({ld.get('meta', '')})",
            f"{rd.get('title', '')} ({rd.get('meta', '')})",
            nm.get("rule", ""),
        ])

    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="DPR_Sentinel_{proj.slug}_audit.csv"'},
    )


@app.get("/api/projects/{project_id}/export.xlsx")
def export_xlsx(project_id: int, db: Session = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    data = serialize_project_detail(db, proj)

    wb = Workbook()
    ws_f = wb.active
    ws_f.title = "Findings"
    ws_f.append(["Finding ID", "Entity", "Category", "Classification", "Confidence %", "Decision", "Summary", "Rule Applied"])
    for f in data["findings"]:
        ws_f.append([f["id"], f["entityLabel"], f["category"], f["classification"], f["confidence"], f["decision"], f["summary"], (f["norm"] or {}).get("rule", "")])

    ws_b = wb.create_sheet("BOQ Audit")
    ws_b.append(["Item No", "Description", "Unit", "Qty", "Rate (INR)", "Stated (INR)", "Computed (INR)", "Status", "Note"])
    for b in data["boqItems"]:
        ws_b.append([b["item"], b["desc"], b["unit"], b["qty"], b["rate"], b["stated"], b["computed"], b["status"], b["note"]])

    ws_a = wb.create_sheet("Audit Trail")
    ws_a.append(["Timestamp", "Actor", "Reference", "Action", "Justification"])
    for a in data["auditLog"]:
        ws_a.append([a["time"], a["user"], a["findingId"], a["action"], a["note"]])

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return StreamingResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="DPR_Sentinel_{proj.slug}_audit.xlsx"'},
    )
