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
    irc_pack_version = Column(String(64), default="IRC:SP:84-2019")
    morth_rev = Column(String(64), default="MoRTH 5th Rev")
    state_code = Column(String(16), default="GJ")
    sor_year = Column(Integer, default=2025)
    circular_cutoff_date = Column(String(32), default="2025-03-31")
    terrain_class = Column(String(32), default="plain_rolling")
    mode = Column(String(32), default="HAM")  # EPC | HAM | BOT
    revision = Column(String(32), default="Rev R1")
    is_sample = Column(Boolean, default=False)
    is_private = Column(Boolean, default=False)
    created_by_user_id = Column(Integer, nullable=True)
    gate1_status = Column(String(32), default="PENDING")  # PASS | BLOCKED | PENDING
    created_at = Column(DateTime(timezone=True), default=utcnow)

    documents = relationship("Document", back_populates="project", cascade="all, delete-orphan")
    ingestion_jobs = relationship("IngestionJob", back_populates="project", cascade="all, delete-orphan")
    canonical_entities = relationship("CanonicalEntity", back_populates="project", cascade="all, delete-orphan")
    chainage_segments = relationship("ChainageSegment", back_populates="project", cascade="all, delete-orphan")
    entity_links = relationship("EntityLink", back_populates="project", cascade="all, delete-orphan")
    schedule_deviations = relationship("ScheduleDeviation", back_populates="project", cascade="all, delete-orphan")
    findings = relationship("Finding", back_populates="project", cascade="all, delete-orphan")
    boq_items = relationship("BoqItem", back_populates="project", cascade="all, delete-orphan")
    audit_events = relationship("AuditEvent", back_populates="project", cascade="all, delete-orphan")


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    doc_code = Column(String(32), nullable=False)
    filename = Column(String(255), nullable=False)
    file_format = Column(String(16), default="PDF")  # PDF | XLSX | CSV | KMZ
    doc_type = Column(String(32), nullable=False)  # DPR | SCHEDULE | DRAWING | BOQ | ALIGNMENT | GIS
    version = Column(String(32), default="v1.0")
    page_count = Column(Integer, default=0)
    sha256 = Column(String(64), nullable=False)
    vector_text_pct = Column(Float, default=100.0)
    quality_gate = Column(String(32), default="PASS")  # PASS | WARN | FAIL | NON_DIGITAL_SUBMISSION
    quality_note = Column(String(255), default="")
    ocr_confidence = Column(Float, default=99.0)
    object_key = Column(String(255), nullable=True)
    extracted_json = Column(JSON, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="documents")
    blob = relationship("DocumentBlob", back_populates="document", uselist=False, cascade="all, delete-orphan")


class DocumentBlob(Base):
    """Persistent file storage in PostgreSQL for PoC (<15 MB) behind ObjectStore HTTP 206 abstraction."""
    __tablename__ = "document_blobs"

    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    content_type = Column(String(128), default="application/pdf")
    size_bytes = Column(Integer, default=0)
    data = Column(LargeBinary, nullable=False)

    document = relationship("Document", back_populates="blob")


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    filename = Column(String(255), default="")
    status = Column(String(32), default="QUEUED")  # QUEUED | EXTRACTING | RECONCILING | READY | FAILED
    progress_pct = Column(Integer, default=0)
    peak_rss_mb = Column(Float, default=0.0)
    duration_ms = Column(Integer, default=0)
    error_msg = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="ingestion_jobs")


class CanonicalEntity(Base):
    __tablename__ = "canonical_entities"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=True, index=True)
    entity_type = Column(String(32), nullable=False, index=True)  # STRUCTURE | TCS | H_CURVE | V_PVI | FACILITY | ANNEXURE | GEOMETRIC
    corridor_track = Column(String(32), default="MAIN")
    side = Column(String(16), default="MCW")  # MCW | SR_LHS | SR_RHS | RAMP | BOTH
    canonical_key = Column(String(160), nullable=False, index=True)
    chainage_start_m = Column(Float, nullable=True, index=True)
    chainage_end_m = Column(Float, nullable=True)
    existing_chainage_m = Column(Float, nullable=True)
    ai_tainted = Column(Boolean, default=False)
    revision = Column(String(32), default="v1.0")
    attributes_json = Column(JSON, default=dict)
    provenance_json = Column(JSON, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="canonical_entities")


class ChainageSegment(Base):
    __tablename__ = "chainage_segments"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    segment_type = Column(String(32), default="MCW")  # MCW | BYPASS | REALIGNMENT | SR_LHS | SR_RHS | RAMP | EQUATION_JUMP
    existing_from_m = Column(Float, nullable=True)
    existing_to_m = Column(Float, nullable=True)
    design_from_m = Column(Float, nullable=True)
    design_to_m = Column(Float, nullable=True)
    equation_jump_m = Column(Float, default=0.0)
    remarks = Column(String(255), default="")

    project = relationship("Project", back_populates="chainage_segments")


class EntityLink(Base):
    __tablename__ = "entity_links"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    source_id = Column(Integer, ForeignKey("canonical_entities.id", ondelete="CASCADE"), nullable=False)
    target_id = Column(Integer, ForeignKey("canonical_entities.id", ondelete="CASCADE"), nullable=False)
    link_method = Column(String(48), default="EXACT_KEY")  # EXACT_KEY | CHAINAGE_TRACK | KMZ_SPATIAL | EQUATION_TRANSFER
    is_ambiguous_zone = Column(Boolean, default=False)
    distance_m = Column(Float, default=0.0)

    project = relationship("Project", back_populates="entity_links")


class ScheduleDeviation(Base):
    __tablename__ = "schedule_deviations"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.id", ondelete="CASCADE"), nullable=True)
    source_path = Column(String(32), default="TABLE_PATH_A")  # TABLE_PATH_A | PROSE_PATH_B
    clause_ref = Column(String(120), default="")
    param_name = Column(String(64), default="")
    chainage_from_m = Column(Float, nullable=True)
    chainage_to_m = Column(Float, nullable=True)
    approved_value = Column(String(120), default="")
    quoted_text = Column(Text, default="")
    page_no = Column(Integer, default=1)

    project = relationship("Project", back_populates="schedule_deviations")


class Finding(Base):
    __tablename__ = "findings"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    fingerprint = Column(String(64), nullable=True, index=True)
    evidence_hash = Column(String(64), nullable=True)
    ai_tainted = Column(Boolean, default=False)
    code = Column(String(32), nullable=False, index=True)
    entity_id = Column(String(64), nullable=False)
    entity_label = Column(String(255), nullable=False)
    category = Column(String(64), nullable=False)
    severity = Column(String(16), default="MAJOR")  # CRITICAL | MAJOR | MINOR | ADVISORY
    classification = Column(String(32), default="CONFIRMED")  # CONFIRMED | POTENTIAL | UNABLE_TO_VALIDATE
    confidence = Column(Integer, default=95)
    decision = Column(String(32), default="PENDING")  # PENDING | APPROVED | REJECTED | MODIFIED | NEEDS_RE_REVIEW
    override_value = Column(String(255), nullable=True)
    chainage_m = Column(Float, nullable=True, index=True)
    code_clause = Column(String(160), default="")
    suggested_action = Column(Text, default="")
    grouped_count = Column(Integer, default=1)
    child_items_json = Column(JSON, default=list)
    is_resolved = Column(Boolean, default=False)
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
    work_category = Column(String(64), default="GENERAL")
    unit = Column(String(32), nullable=False)
    qty = Column(Float, nullable=False)
    rate = Column(Float, nullable=False)
    stated_amount = Column(Float, nullable=False)
    computed_amount = Column(Float, nullable=False)
    formula_str = Column(String(255), nullable=True)
    is_hardcoded_override = Column(Boolean, default=False)
    sor_band_status = Column(String(64), default="NOT_CHECKED")
    mad_z_score = Column(Float, nullable=True)
    tfidf_dupe_of = Column(String(64), nullable=True)
    status = Column(String(32), default="OK")  # OK | ERR_MATH | ERR_DUP | WARN_DRW | WARN_SOR | WARN_MAD | WARN_FORMULA
    note = Column(String(255), default="Verified")
    page_no = Column(Integer, default=1)
    bbox_json = Column(JSON, nullable=True)
    finding_code = Column(String(32), nullable=True)
    finding_fingerprint = Column(String(64), nullable=True)

    project = relationship("Project", back_populates="boq_items")


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    finding_code = Column(String(64), nullable=False)
    finding_fingerprint = Column(String(64), nullable=True)
    actor = Column(String(128), nullable=False)
    role = Column(String(32), default="SYSTEM")
    action = Column(String(32), nullable=False)  # INGESTED | PIPELINE_RUN | APPROVED | REJECTED | MODIFIED | NEEDS_RE_REVIEW | EMAIL_SENT | ROLE_CHANGED
    note = Column(Text, nullable=False)
    prev_event_hash = Column(String(64), default="GENESIS")
    event_hash = Column(String(64), default="")
    created_at = Column(DateTime(timezone=True), default=utcnow)

    project = relationship("Project", back_populates="audit_events")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    full_name = Column(String(128), nullable=False)
    password_hash = Column(String(255), nullable=True)
    role = Column(String(32), default="VIEWER", nullable=False)  # ADMIN | LEAD_ENGINEER | REVIEWER | CONSULTANT | VIEWER
    is_verified = Column(Boolean, default=True)
    last_login_at = Column(DateTime(timezone=True), default=utcnow)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class OtpToken(Base):
    __tablename__ = "otp_tokens"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), index=True, nullable=False)
    auth_mode = Column(String(16), default="reset")  # reset | register | login
    requested_name = Column(String(128), nullable=True)
    requested_role = Column(String(32), default="REVIEWER", nullable=False)
    otp_hash = Column(String(64), nullable=False)
    attempts = Column(Integer, default=0)
    used = Column(Boolean, default=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)
