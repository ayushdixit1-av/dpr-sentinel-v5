from datetime import datetime, timezone
from sqlalchemy import (
    Column, Integer, String, Float, Text, Boolean, DateTime, ForeignKey, LargeBinary, JSON
)
from sqlalchemy.orm import relationship
from .db import Base


def utcnow():
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, index=True)
    slug = Column(String(120), unique=True, index=True, nullable=False)
    name = Column(String(255), nullable=False)
    code_pack = Column(String(64), default="IRC:SP:84-2019")
    morth_rev = Column(String(64), default="MoRTH 5th Rev")
    mode = Column(String(32), default="EPC")
    revision = Column(String(32), default="Rev R1")
    is_sample = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    documents = relationship("Document", back_populates="project", cascade="all, delete-orphan")
    findings = relationship("Finding", back_populates="project", cascade="all, delete-orphan")
    boq_items = relationship("BoqItem", back_populates="project", cascade="all, delete-orphan")
    audit_events = relationship("AuditEvent", back_populates="project", cascade="all, delete-orphan")


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    doc_code = Column(String(32), nullable=False)
    filename = Column(String(255), nullable=False)
    doc_type = Column(String(32), nullable=False)  # DPR | SCHEDULE | DRAWING | BOQ
    version = Column(String(32), default="v1.0")
    page_count = Column(Integer, default=0)
    sha256 = Column(String(64), nullable=False)
    quality_gate = Column(String(16), default="PASS")  # PASS | WARN | FAIL
    quality_note = Column(String(255), default="")
    ocr_confidence = Column(Float, default=99.0)
    extracted_json = Column(JSON, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="documents")
    blob = relationship("DocumentBlob", back_populates="document", uselist=False, cascade="all, delete-orphan")


class DocumentBlob(Base):
    """Persistent PDF storage in Neon PostgreSQL so Render restarts never lose files."""
    __tablename__ = "document_blobs"

    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    content_type = Column(String(64), default="application/pdf")
    size_bytes = Column(Integer, default=0)
    data = Column(LargeBinary, nullable=False)

    document = relationship("Document", back_populates="blob")


class Finding(Base):
    __tablename__ = "findings"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    code = Column(String(32), nullable=False, index=True)
    entity_id = Column(String(64), nullable=False)
    entity_label = Column(String(255), nullable=False)
    category = Column(String(64), nullable=False)
    classification = Column(String(32), default="CONFIRMED")  # CONFIRMED | POTENTIAL | UNABLE_TO_VALIDATE
    confidence = Column(Integer, default=95)
    decision = Column(String(32), default="PENDING")  # PENDING | APPROVED | REJECTED | MODIFIED
    override_value = Column(String(255), nullable=True)
    summary = Column(Text, nullable=False)
    left_doc_json = Column(JSON, default=dict)
    right_doc_json = Column(JSON, default=dict)
    norm_json = Column(JSON, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="findings")


class BoqItem(Base):
    __tablename__ = "boq_items"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    item_no = Column(String(32), nullable=False)
    description = Column(Text, nullable=False)
    unit = Column(String(32), nullable=False)
    qty = Column(Float, nullable=False)
    rate = Column(Float, nullable=False)
    stated_amount = Column(Float, nullable=False)
    computed_amount = Column(Float, nullable=False)
    status = Column(String(32), default="OK")  # OK | ERR_MATH | ERR_DUP | WARN_DRW
    note = Column(String(255), default="Verified")
    page_no = Column(Integer, default=1)
    bbox_json = Column(JSON, nullable=True)
    finding_code = Column(String(32), nullable=True)

    project = relationship("Project", back_populates="boq_items")


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    finding_code = Column(String(64), nullable=False)
    actor = Column(String(128), nullable=False)
    action = Column(String(32), nullable=False)  # INGESTED | PIPELINE_RUN | APPROVED | REJECTED | MODIFIED | EMAIL_SENT
    note = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="audit_events")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    full_name = Column(String(128), nullable=False)
    role = Column(String(32), default="VIEWER", nullable=False)  # ADMIN | LEAD_ENGINEER | REVIEWER | VIEWER
    is_verified = Column(Boolean, default=True)
    last_login_at = Column(DateTime(timezone=True), default=utcnow)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class OtpToken(Base):
    __tablename__ = "otp_tokens"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), index=True, nullable=False)
    requested_name = Column(String(128), nullable=True)
    requested_role = Column(String(32), default="REVIEWER", nullable=False)
    otp_hash = Column(String(64), nullable=False)
    attempts = Column(Integer, default=0)
    used = Column(Boolean, default=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)

