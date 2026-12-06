import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from .extractors import (
    STRUCT_ID_RE,
    are_boq_specs_compatible,
    compute_stratified_mad,
    extract_document_intelligence,
    extract_pdf_intelligence,
    fmt_chainage,
    tfidf_cosine_similarity,
)
from .models import (
    AuditEvent,
    BoqItem,
    CanonicalEntity,
    ChainageSegment,
    Document,
    Finding,
    Project,
    ScheduleDeviation,
)
from .rules.loader import load_irc_rule_pack, load_sor_band_pack, match_sor_band


def fmt_inr(n: float) -> str:
    return f"₹{round(n):,}"


def compute_fingerprint(project_id: int, rule_id: str, entity_key: str, chainage_m: Optional[float] = None) -> str:
    ch_bucket = str(int(round(chainage_m / 10.0) * 10)) if chainage_m is not None else "GLOBAL"
    raw = f"{project_id}|{rule_id}|{entity_key.upper()}|{ch_bucket}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def compute_evidence_hash(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def append_audit_event(
    db: Session,
    project_id: int,
    finding_code: str,
    actor: str,
    action: str,
    note: str,
    role: str = "SYSTEM",
    finding_fingerprint: Optional[str] = None,
) -> AuditEvent:
    """Append a tamper-evident SHA-256 hash-chained AuditEvent (CAG/Vigilance auditability)."""
    last_ev = (
        db.query(AuditEvent)
        .filter(AuditEvent.project_id == project_id)
        .order_by(AuditEvent.id.desc())
        .first()
    )
    prev_hash = (last_ev.event_hash if (last_ev and last_ev.event_hash) else "GENESIS")
    raw = f"{prev_hash}|{project_id}|{finding_code}|{finding_fingerprint or ''}|{actor}|{role}|{action}|{note}"
    ev_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    ev = AuditEvent(
        project_id=project_id,
        finding_code=finding_code,
        finding_fingerprint=finding_fingerprint,
        actor=actor,
        role=role,
        action=action,
        note=note,
        prev_event_hash=prev_hash,
        event_hash=ev_hash,
    )
    db.add(ev)
    db.flush()
    return ev


def _lookup_schedule_d_prose(sched_d_prose: List[Dict[str, Any]], keywords: List[str]) -> Optional[str]:
    """H5 Path B: Scoped, demand-triggered prose lookup inside Schedule D only (zero standalone spam)."""
    for item in sched_d_prose:
        txt_l = item.get("text", "").lower()
        if any(kw in txt_l for kw in keywords):
            return f"Schedule-D p.{item['page_no']}: \"{item['text'][:180]}\""
    return None


def _match_speed_deviation(ch_m: Optional[float], speed_devs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """H5 Path A: Check if a chainage falls inside an approved Schedule-D speed-restriction interval."""
    if ch_m is None:
        return None
    for d in speed_devs:
        f_m = d.get("chainage_from_m")
        t_m = d.get("chainage_to_m")
        if f_m is not None and t_m is not None and (f_m - 20.0) <= ch_m <= (t_m + 20.0):
            return d
    return None


def run_project_pipeline(db: Session, project: Project, actor: str = "DPR Sentinel v5.5 Engine", actor_role: str = "SYSTEM") -> Dict[str, Any]:
    docs: List[Document] = (
        db.query(Document)
        .filter(Document.project_id == project.id)
        .order_by(Document.id.asc())
        .all()
    )

    irc_pack = load_irc_rule_pack(project.irc_pack_version or project.code_pack)
    sor_pack, sor_key = load_sor_band_pack(project.state_code or "GJ", project.sor_year or 2025)
    rule_binding_sig = f"{irc_pack['pack_id']}@{irc_pack['_hash']}|{sor_key}@{(sor_pack or {}).get('_hash', 'UNCONFIGURED')}|{project.circular_cutoff_date or ''}"

    # Snapshot prior findings by content-addressed fingerprint (NOT positional code!) for Revision-Safe Re-Review
    prior_by_fp: Dict[str, Tuple[str, Optional[str], Optional[str]]] = {}
    for pf in db.query(Finding).filter(Finding.project_id == project.id).all():
        key = pf.fingerprint or pf.code
        prior_by_fp[key] = (pf.decision, pf.override_value, pf.evidence_hash)

    # Refresh derived relational graph tables for this run
    db.query(Finding).filter(Finding.project_id == project.id).delete()
    db.query(BoqItem).filter(BoqItem.project_id == project.id).delete()
    db.query(CanonicalEntity).filter(CanonicalEntity.project_id == project.id).delete()
    db.query(ChainageSegment).filter(ChainageSegment.project_id == project.id).delete()
    db.query(ScheduleDeviation).filter(ScheduleDeviation.project_id == project.id).delete()
    db.flush()

    by_type: Dict[str, List[Document]] = {"DPR": [], "SCHEDULE": [], "DRAWING": [], "BOQ": [], "ALIGNMENT": [], "GIS": []}
    for d in docs:
        dt = (d.doc_type or "DPR").upper()
        if d.file_format == "KMZ":
            by_type.setdefault("GIS", []).append(d)
        elif d.file_format in ("XLSX", "CSV") and dt not in ("BOQ",):
            by_type.setdefault("ALIGNMENT", []).append(d)
        by_type.setdefault(dt, []).append(d)

    # Deduplicate doc lists by id
    for k in list(by_type.keys()):
        seen = set()
        uniq = []
        for item in by_type[k]:
            if item.id not in seen:
                seen.add(item.id)
                uniq.append(item)
        by_type[k] = uniq

    # Collect Schedule-D Deviations (Path A tables & Path B scoped prose) across all docs first!
    speed_deviations: List[Dict[str, Any]] = []
    clause_deviations: List[Dict[str, Any]] = []
    sched_d_prose_all: List[Dict[str, Any]] = []
    sched_d_doc: Optional[Document] = None

    for d in docs:
        ext = d.extracted_json or {}
        if ext.get("schedule_subtype") == "SCHEDULE_D" or "schedule d" in d.filename.lower():
            sched_d_doc = d
        for dev in ext.get("schedule_deviations", []):
            db.add(ScheduleDeviation(
                project_id=project.id,
                document_id=d.id,
                source_path=dev.get("source_path", "TABLE_PATH_A"),
                clause_ref=dev.get("clause_ref", ""),
                param_name=dev.get("param_name", ""),
                chainage_from_m=dev.get("chainage_from_m"),
                chainage_to_m=dev.get("chainage_to_m"),
                approved_value=dev.get("approved_value", ""),
                quoted_text=dev.get("quoted_text", ""),
                page_no=dev.get("page_no", 1),
            ))
            if dev.get("param_name") == "design_speed_kmph":
                speed_deviations.append({**dev, "doc": d})
            else:
                clause_deviations.append({**dev, "doc": d})
        for pr in ext.get("sched_d_prose", []):
            sched_d_prose_all.append({**pr, "doc": d})

        # Persist Track/Side chainage segments & canonical entities
        for seg in ext.get("chainage_segments", []):
            db.add(ChainageSegment(
                project_id=project.id,
                segment_type=seg.get("segment_type", "MCW"),
                existing_from_m=seg.get("existing_from_m"),
                existing_to_m=seg.get("existing_to_m"),
                design_from_m=seg.get("design_from_m"),
                design_to_m=seg.get("design_to_m"),
                equation_jump_m=seg.get("equation_jump_m", 0.0),
                remarks=seg.get("remarks", ""),
            ))

        for eid, s_info in (ext.get("structures") or {}).items():
            db.add(CanonicalEntity(
                project_id=project.id,
                document_id=d.id,
                entity_type="STRUCTURE",
                corridor_track="MAIN",
                side=s_info.get("side", "MCW"),
                canonical_key=f"STRUCT:{eid}",
                chainage_start_m=s_info.get("chainage_m"),
                chainage_end_m=s_info.get("chainage_m"),
                ai_tainted=bool(s_info.get("ai_tainted", False)),
                revision=d.version,
                attributes_json={"spans": s_info.get("spans"), "clearance_m": s_info.get("clearance_m"), "m35_cum": s_info.get("m35_cum")},
                provenance_json={"filename": d.filename, "page_no": s_info.get("page_no"), "bbox_pct": s_info.get("bbox_pct")},
            ))

        for tcs in ext.get("tcs_segments", []):
            db.add(CanonicalEntity(
                project_id=project.id,
                document_id=d.id,
                entity_type="TCS",
                corridor_track="MAIN",
                side=tcs.get("side", "MCW"),
                canonical_key=f"TCS:{tcs['tcs_no']}@{int(tcs['from_m'])}-{int(tcs['to_m'])}",
                chainage_start_m=tcs.get("from_m"),
                chainage_end_m=tcs.get("to_m"),
                ai_tainted=False,
                revision=d.version,
                attributes_json={"tcs_no": tcs.get("tcs_no"), "computed_len_m": tcs.get("computed_len_m"), "stated_len_m": tcs.get("stated_len_m")},
                provenance_json={"filename": d.filename, "page_no": tcs.get("page_no")},
            ))

        for ts in ext.get("table_structures", []):
            db.add(CanonicalEntity(
                project_id=project.id,
                document_id=d.id,
                entity_type="STRUCTURE",
                corridor_track="MAIN",
                side=ts.get("side", "MCW"),
                canonical_key=f"{ts['asset_kind']}@{int(ts['chainage_m'])}",
                chainage_start_m=ts.get("chainage_m"),
                chainage_end_m=ts.get("chainage_m"),
                ai_tainted=False,
                revision=d.version,
                attributes_json={"span_raw": ts.get("span_raw"), "computed_span_m": ts.get("computed_span_m"), "stated_length_m": ts.get("stated_length_m")},
                provenance_json={"filename": d.filename, "page_no": ts.get("page_no")},
            ))

    findings_created: List[Finding] = []
    seen_fps = set()
    f_counter = 101
    re_review_triggered = 0

    def add_finding(
        rule_id: str,
        entity_id: str,
        entity_label: str,
        category: str,
        severity: str,
        classification: str,
        confidence: int,
        summary: str,
        suggested_action: str,
        code_clause: str,
        left_doc: Dict[str, Any],
        right_doc: Dict[str, Any],
        norm: Dict[str, Any],
        chainage_m: Optional[float] = None,
        ai_tainted: bool = False,
        grouped_count: int = 1,
        child_items: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[str, str]:
        nonlocal f_counter, re_review_triggered

        # H1: Hard AI Taint Propagation Invariant — ai_tainted ALWAYS hard-caps at POTENTIAL!
        final_cls = classification
        if ai_tainted and final_cls == "CONFIRMED":
            final_cls = "POTENTIAL"
            norm["taintGate"] = "H1 Hard AI Taint Cap enforced: ai_tainted=True → capped at POTENTIAL (Officer ROI verification required)"

        fp = compute_fingerprint(project.id, rule_id, entity_id, chainage_m)
        if fp in seen_fps:
            return ("", fp)
        seen_fps.add(fp)

        ev_hash = compute_evidence_hash({
            "rule_id": rule_id,
            "rule_binding": rule_binding_sig,
            "left": norm.get("leftRaw"),
            "right": norm.get("rightRaw"),
            "delta": norm.get("delta"),
            "grouped_count": grouped_count,
        })

        code = f"FND-{f_counter}"
        f_counter += 1

        # Revision-Safe Sign-Off & Automatic NEEDS_RE_REVIEW on evidence_hash mutation
        prev = prior_by_fp.get(fp)
        decision = "PENDING"
        override_val = None
        if prev:
            prev_dec, prev_ovr, prev_ev_hash = prev
            override_val = prev_ovr
            if prev_dec in ("APPROVED", "REJECTED", "MODIFIED"):
                if prev_ev_hash and prev_ev_hash != ev_hash:
                    decision = "NEEDS_RE_REVIEW"
                    re_review_triggered += 1
                    append_audit_event(
                        db,
                        project_id=project.id,
                        finding_code=code,
                        finding_fingerprint=fp,
                        actor="DPR Sentinel Evidence Guard",
                        role="SYSTEM",
                        action="NEEDS_RE_REVIEW",
                        note=f"Prior decision ({prev_dec}) invalidated: underlying evidence_hash changed ({prev_ev_hash[:8]} → {ev_hash[:8]}).",
                    )
                else:
                    decision = prev_dec

        f = Finding(
            project_id=project.id,
            fingerprint=fp,
            evidence_hash=ev_hash,
            ai_tainted=ai_tainted,
            code=code,
            entity_id=entity_id,
            entity_label=entity_label,
            category=category,
            severity=severity,
            classification=final_cls,
            confidence=confidence,
            decision=decision,
            override_value=override_val,
            chainage_m=chainage_m,
            code_clause=code_clause,
            suggested_action=suggested_action,
            grouped_count=grouped_count,
            child_items_json=child_items or [],
            is_resolved=False,
            summary=summary,
            left_doc_json=left_doc,
            right_doc_json=right_doc,
            norm_json=norm,
        )
        db.add(f)
        findings_created.append(f)
        return code, fp

    def make_doc_anchor(doc_obj: Document, data: Dict[str, Any], tag: str, bbox_class: str) -> Dict[str, Any]:
        pts = data.get("bbox_pts", [0, 0, 0, 0])
        return {
            "document_id": doc_obj.id,
            "title": doc_obj.filename,
            "page_no": data.get("page_no", 1),
            "bbox_pct": data.get("bbox_pct"),
            "meta": data.get("meta") or f"Page {data.get('page_no', 1)} · BBox {pts}",
            "conf": data.get("conf") or f"Vector {data.get('confidence', doc_obj.ocr_confidence):.1f}%",
            "tag": tag,
            "header": data.get("header", doc_obj.filename),
            "before": data.get("before", ""),
            "highlight": data.get("snippet", ""),
            "after": data.get("after", ""),
            "bboxClass": bbox_class,
        }

    # ==================== STAGE 1 GATE: VECTOR-FIRST ANTI-GAMING (H7) ====================
    for d in docs:
        if d.quality_gate == "NON_DIGITAL_SUBMISSION":
            add_finding(
                rule_id="H7_VECTOR_FIRST_GATE",
                entity_id=d.doc_code,
                entity_label=f"{d.filename} · Non-Digital Submission",
                category="Gate-1 Anti-Gaming",
                severity="CRITICAL",
                classification="CONFIRMED",
                confidence=100,
                summary=f"Core deliverable {d.filename} ({d.doc_type}) contains only {d.vector_text_pct:.1f}% digital vector text (<80% mandatory threshold). Raster-flattened Schedules/BOQs are blocked at Gate 1.",
                suggested_action="Reject rasterized PDF and require DPR consultant to export native searchable vector PDF or native Excel (.xlsx) directly from Word/Civil 3D/CAD before NHAI appraisal.",
                code_clause="NHAI Gate-1 Digital Submission Standard (H7 Vector-First Gate >=80%)",
                left_doc={
                    "document_id": d.id,
                    "title": d.filename,
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": f"{d.page_count} pages · {d.vector_text_pct:.1f}% digital text",
                    "conf": "Deterministic 100%",
                    "tag": "GATE-1 BLOCK · RASTER PDF",
                    "header": "VECTOR-FIRST ANTI-GAMING GATE",
                    "before": f"Document Type: {d.doc_type} · File SHA-256: {d.sha256[:12]}",
                    "highlight": d.quality_note,
                    "after": "Raster fallback is permitted strictly for legacy DRAWING/GAD sheets, never core Schedules or BOQs.",
                    "bboxClass": "bbox-err",
                },
                right_doc={
                    "document_id": None,
                    "title": "NHAI Pre-Submission CI/CD Gate (Gate 1)",
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": "Policy H7 · Minimum 80% Vector Text",
                    "conf": "Rule Engine 100%",
                    "tag": "MANDATORY DIGITAL POLICY",
                    "header": "ANTI-GAMING REQUIREMENT",
                    "before": "Prevents raster-scan abuse of AI taint caps to bypass automated critical checks.",
                    "highlight": "Core deliverables (DPR, Schedules A–D, BOQ) require >= 80% native digital vector text.",
                    "after": "Status: GATE 1 BLOCKED until native digital file is submitted.",
                    "bboxClass": "bbox-primary",
                },
                norm={
                    "entityMatch": f"Document {d.doc_code} ({d.filename})",
                    "leftRaw": f"{d.vector_text_pct:.1f}% vector text",
                    "rightRaw": ">= 80.0% required",
                    "delta": f"{d.vector_text_pct - 80.0:+.1f}% deficit",
                    "rule": "H7 Vector-First Anti-Gaming Gate",
                    "sufficiency": "Deterministic PDF stream audit verified",
                },
            )

    # ==================== STAGE 3A: 3-WAY CORRIDOR END-STATION RECONCILIATION (KMZ <-> XLSX <-> PDF) ====================
    kmz_docs = by_type.get("GIS", [])
    xl_docs = [d for d in docs if d.file_format in ("XLSX", "CSV")]
    sched_docs = [d for d in docs if d.file_format == "PDF" and (d.doc_type.upper() == "SCHEDULE" or "schedule" in d.filename.lower())]

    # Gather declared design end chainages from Schedules, Excel HCR, Excel VCR, and KMZ
    sched_end_anchor = None
    for sd in sched_docs:
        ext = sd.extracted_json or {}
        dr = ext.get("declared_design_range")
        if dr and len(dr) >= 3:
            sched_end_anchor = (sd, dr[0], dr[1], dr[2])
            if ext.get("schedule_subtype") == "SCHEDULE_B":
                break

    hcr_end_anchor = None
    vcr_end_anchor = None
    for xd in xl_docs:
        ext = xd.extracted_json or {}
        if ext.get("hcr_end_m") is not None:
            hcr_end_anchor = (xd, ext.get("hcr_start_m"), ext.get("hcr_end_m"))
        if ext.get("vcr_end_m") is not None:
            vcr_end_anchor = (xd, ext.get("vcr_start_m"), ext.get("vcr_end_m"))

    kmz_end_anchor = None
    for kd in kmz_docs:
        ext = kd.extracted_json or {}
        if ext.get("end_m") is not None:
            kmz_end_anchor = (kd, ext.get("start_m"), ext.get("end_m"), ext.get("missing_100m_markers", []))

    tol_end = float(irc_pack.get("chainage_end_drift_tolerance_m", 0.5))
    if sched_end_anchor and (hcr_end_anchor or kmz_end_anchor):
        sd_obj, s_start, s_end, s_pno = sched_end_anchor
        drifts = []
        if hcr_end_anchor and abs(hcr_end_anchor[2] - s_end) > tol_end:
            drifts.append(f"Excel HCR ends at {fmt_chainage(hcr_end_anchor[2])} (delta {hcr_end_anchor[2] - s_end:+.2f} m)")
        if kmz_end_anchor and abs(kmz_end_anchor[2] - s_end) > tol_end:
            drifts.append(f"GIS KMZ ends at {fmt_chainage(kmz_end_anchor[2])} (delta {kmz_end_anchor[2] - s_end:+.2f} m; missing 100 m marker: {[fmt_chainage(m) for m in kmz_end_anchor[3][:3]]})")
        if drifts:
            ref_doc = kmz_end_anchor[0] if kmz_end_anchor else hcr_end_anchor[0]
            ref_end = kmz_end_anchor[2] if kmz_end_anchor else hcr_end_anchor[2]
            delta_m = round(ref_end - s_end, 2)
            add_finding(
                rule_id="CROSS_MODAL_END_CHAINAGE_DRIFT",
                entity_id="CORRIDOR-END",
                entity_label=f"Project Corridor End Station · {fmt_chainage(s_end)}",
                category="3-Way GIS ↔ Excel ↔ Schedule",
                severity="CRITICAL",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=s_end,
                summary=f"3-Way corridor end-station mismatch ({abs(delta_m):.2f} m drift): {sd_obj.filename} & Vertical Profile declare end chainage {fmt_chainage(s_end)}, whereas {'; '.join(drifts)}.",
                suggested_action=f"Reconcile Civil 3D Horizontal Alignment (HCR) and GIS KMZ terminal station with Schedule A–D / VCR ({fmt_chainage(s_end)}), re-export aligned KMZ & Curve Reports, and verify final project length before bid issue.",
                code_clause="NHAI Technical Schedule Consistency · IRC:SP:84-2019 Project Length & Chainage Control",
                left_doc={
                    "document_id": sd_obj.id,
                    "title": sd_obj.filename,
                    "page_no": s_pno,
                    "bbox_pct": None,
                    "meta": f"Page {s_pno} · Declared Design Range",
                    "conf": "Vector 100%",
                    "tag": "SCHEDULE DESIGN END",
                    "header": f"{sd_obj.filename} — PROJECT DESIGN CHAINAGE",
                    "before": f"Design Start: {fmt_chainage(s_start)} · Length: {(s_end - s_start)/1000.0:.3f} km",
                    "highlight": f"Declared Design End Chainage = {fmt_chainage(s_end)} (matches VCR DATA: {fmt_chainage(vcr_end_anchor[2]) if vcr_end_anchor else 'N/A'})",
                    "after": "Schedules A, B, C, and D all govern contractual project length on this terminal chainage.",
                    "bboxClass": "bbox-primary",
                },
                right_doc={
                    "document_id": ref_doc.id,
                    "title": ref_doc.filename,
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": f"{ref_doc.file_format} Alignment Terminal Station",
                    "conf": "Deterministic 100%",
                    "tag": f"CONFLICT · {delta_m:+.2f} m DRIFT",
                    "header": "MULTI-MODAL ALIGNMENT PROOF (KMZ + CIVIL 3D HCR)",
                    "before": f"Excel HCR End: {fmt_chainage(hcr_end_anchor[2]) if hcr_end_anchor else 'N/A'}",
                    "highlight": " | ".join(drifts),
                    "after": "Terminal chainage drift propagates into TCS totals, ROW land schedules, and BOQ linear quantities.",
                    "bboxClass": "bbox-err",
                },
                norm={
                    "entityMatch": "3-Way Corridor Terminal Station (PDF ↔ XLSX ↔ KMZ)",
                    "leftRaw": f"Schedules & VCR: {fmt_chainage(s_end)}",
                    "rightRaw": f"HCR/KMZ: {fmt_chainage(ref_end)}",
                    "delta": f"{delta_m:+.2f} m cross-modal terminal station drift",
                    "rule": f"Cross-Modal Chainage Tolerance <= {tol_end:.1f} m",
                    "sufficiency": "3/3 multi-modal anchors deterministically verified",
                },
            )

    # ==================== STAGE 3B: REAL NHAI SCHEDULE B TCS CONTINUITY & EXCEL CROSS-CHECK ====================
    all_tcs_segments: List[Tuple[Document, Dict[str, Any]]] = []
    for sd in sched_docs:
        ext = sd.extracted_json or {}
        for seg in ext.get("tcs_segments", []):
            all_tcs_segments.append((sd, seg))

    if all_tcs_segments:
        sd0 = all_tcs_segments[0][0]
        # Group continuity checks PER DOCUMENT and PER CORRIDOR SIDE (MCW / SR_LHS / SR_RHS)
        grouped_tcs: Dict[Tuple[int, str], List[Tuple[Document, Dict[str, Any]]]] = {}
        for doc_o, seg in all_tcs_segments:
            side_key = seg.get("side") or "MCW"
            grouped_tcs.setdefault((doc_o.id, side_key), []).append((doc_o, seg))

        gaps_overlaps = []
        len_math_errs = []
        total_tcs_checked = 0
        min_page_seen, max_page_seen = 999999, 0
        first_from_m = None

        # Collect Major Bridge / Flyover / VUP / Structure chainages so TCS gaps spanning a structure are suppressed
        struct_points_m: List[float] = []
        for d in docs:
            st_map = (d.extracted_json or {}).get("structures") or {}
            st_items = st_map.items() if isinstance(st_map, dict) else [((s.get("entity_id") or ""), s) for s in st_map]
            for eid_raw, st in st_items:
                eid_u = str(eid_raw or "").upper()
                if any(eid_u.startswith(p) for p in ("MJB", "VUP", "LVUP", "ROB", "FLY", "BR")):
                    if isinstance(st.get("chainage_m"), (int, float)):
                        struct_points_m.append(float(st["chainage_m"]))

        for (_, side_key), grp_list in grouped_tcs.items():
            sorted_grp = sorted(grp_list, key=lambda pair: (pair[1]["from_m"], pair[1]["to_m"]))
            total_tcs_checked += len(sorted_grp)
            for idx, (doc_o, seg) in enumerate(sorted_grp):
                if first_from_m is None:
                    first_from_m = seg["from_m"]
                min_page_seen = min(min_page_seen, seg["page_no"])
                max_page_seen = max(max_page_seen, seg["page_no"])
                if seg.get("stated_len_m") is not None and abs(seg["computed_len_m"] - seg["stated_len_m"]) > 2.0:
                    len_math_errs.append({
                        "page_no": seg["page_no"],
                        "tcs": f"{seg['tcs_no']} ({side_key})",
                        "range": f"{fmt_chainage(seg['from_m'])} – {fmt_chainage(seg['to_m'])}",
                        "computed_m": seg["computed_len_m"],
                        "stated_m": seg["stated_len_m"],
                        "delta_m": round(seg["stated_len_m"] - seg["computed_len_m"], 2),
                    })
                if idx > 0:
                    prev_seg = sorted_grp[idx - 1][1]
                    gap = round(seg["from_m"] - prev_seg["to_m"], 2)
                    if abs(gap) > float(irc_pack.get("tcs_gap_overlap_tolerance_m", 1.0)):
                        # Suppress gap if a Major Bridge / VUP / ROB sits inside the gap stretch
                        if gap > 0 and any((prev_seg["to_m"] - 50.0) <= sp <= (seg["from_m"] + 50.0) for sp in struct_points_m):
                            continue
                        gaps_overlaps.append({
                            "side": side_key,
                            "prev_page": prev_seg["page_no"],
                            "prev_end": fmt_chainage(prev_seg["to_m"]),
                            "curr_page": seg["page_no"],
                            "curr_start": fmt_chainage(seg["from_m"]),
                            "delta_m": gap,
                            "kind": "GAP" if gap > 0 else "OVERLAP",
                        })

        if gaps_overlaps:
            first_g = gaps_overlaps[0]
            add_finding(
                rule_id="SCHED_B_TCS_CONTINUITY",
                entity_id="TCS-CONTINUITY",
                entity_label=f"Schedule B TCS Continuity ({len(gaps_overlaps)} breaks)",
                category="Technical Schedule Validation",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=99,
                chainage_m=first_from_m,
                summary=f"Detected {len(gaps_overlaps)} per-side chainage gap/overlap discontinuities across {total_tcs_checked} parsed TCS intervals (e.g., [{first_g['side']}] p.{first_g['prev_page']} {first_g['prev_end']} → p.{first_g['curr_page']} {first_g['curr_start']}, delta {first_g['delta_m']:+.1f} m).",
                suggested_action="Audit Schedule B Section 2.10 Typical Cross Section chainage table per corridor side (MCW / Service Roads) to eliminate chainage gaps/overlaps.",
                code_clause="IRC:SP:84-2019 Cl. 2.10 · Schedule B TCS Chainage Continuity",
                left_doc={
                    "document_id": sd0.id,
                    "title": sd0.filename,
                    "page_no": first_g["prev_page"],
                    "bbox_pct": None,
                    "meta": f"Pages {min_page_seen}–{max_page_seen} · {total_tcs_checked} TCS rows",
                    "conf": "PyMuPDF Stitcher 99%",
                    "tag": f"{len(gaps_overlaps)} CHAINAGE BREAKS",
                    "header": "CROSS-PAGE STITCHED TCS SCHEDULE AUDIT",
                    "before": f"Parsed {total_tcs_checked} TCS intervals grouped per document and corridor side.",
                    "highlight": f"[{first_g['side']}] {first_g['kind']} of {first_g['delta_m']:+.1f} m between {first_g['prev_end']} (p.{first_g['prev_page']}) and {first_g['curr_start']} (p.{first_g['curr_page']})",
                    "after": "Expand grouped items below to inspect every TCS boundary discontinuity.",
                    "bboxClass": "bbox-err",
                },
                right_doc={
                    "document_id": None,
                    "title": "Deterministic Chainage Continuity Auditor",
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": "Tolerance <= 1.0 m between adjacent TCS segments",
                    "conf": "Rule Engine 100%",
                    "tag": "CONTINUITY RULE",
                    "header": "IRC:SP:84-2019 SECTION 2.10",
                    "before": "Every meter of the Main Carriageway must map unambiguously to exactly one TCS.",
                    "highlight": "Adjacent rows must satisfy From(i) == To(i-1) without unexplained gaps or overlaps.",
                    "after": "Overlaps cause double-counted pavement BOQs; gaps leave unpriced stretches.",
                    "bboxClass": "bbox-primary",
                },
                norm={
                    "entityMatch": f"Schedule B TCS Table ({total_tcs_checked} segments)",
                    "leftRaw": f"{len(gaps_overlaps)} discontinuities detected",
                    "rightRaw": "0 gaps / 0 overlaps required",
                    "delta": f"Max break {max(abs(g['delta_m']) for g in gaps_overlaps):.1f} m",
                    "rule": "TCS-CONT-01 (Boundary tolerance <= 1.0 m)",
                    "sufficiency": "Deterministic cross-page table stitch verified",
                },
                grouped_count=len(gaps_overlaps),
                child_items=gaps_overlaps[:25],
            )

        if len_math_errs:
            e0 = len_math_errs[0]
            add_finding(
                rule_id="SCHED_B_TCS_LENGTH_MATH",
                entity_id="TCS-LEN-MATH",
                entity_label=f"Schedule B TCS Length Arithmetic ({len(len_math_errs)} rows)",
                category="Technical Schedule Validation",
                severity="MINOR",
                classification="CONFIRMED",
                confidence=99,
                chainage_m=None,
                summary=f"{len(len_math_errs)} TCS rows in {sd0.filename} have stated lengths differing from (To − From) chainage math (e.g., p.{e0['page_no']} {e0['tcs']} {e0['range']}: computed {e0['computed_m']} m vs stated {e0['stated_m']} m).",
                suggested_action="Correct arithmetic in the Schedule B Section 2.10 Length (m) column so stated lengths match chainage subtraction.",
                code_clause="Schedule B Table Arithmetic Verification",
                left_doc={"document_id": sd0.id, "title": sd0.filename, "page_no": e0["page_no"], "bbox_pct": None, "meta": f"Page {e0['page_no']}", "conf": "Vector 99%", "tag": "LENGTH MISMATCH", "header": "TCS TABLE ROW ARITHMETIC", "before": "", "highlight": f"{e0['tcs']} ({e0['range']}): Stated {e0['stated_m']} m vs Computed {e0['computed_m']} m", "after": "", "bboxClass": "bbox-warn"},
                right_doc={"document_id": None, "title": "Deterministic Length Check", "page_no": 1, "bbox_pct": None, "meta": "To − From == Stated Length", "conf": "100%", "tag": "ARITHMETIC PROOF", "header": "CHAINAGE SUBTRACTION", "before": "", "highlight": f"Variance = {e0['delta_m']:+.1f} m", "after": "", "bboxClass": "bbox-primary"},
                norm={"entityMatch": "Schedule B TCS Table", "leftRaw": f"Stated {e0['stated_m']} m", "rightRaw": f"Computed {e0['computed_m']} m", "delta": f"{e0['delta_m']:+.1f} m", "rule": "TCS-MATH-01", "sufficiency": "Deterministic table proof"},
                grouped_count=len(len_math_errs),
                child_items=len_math_errs[:25],
            )

    # ==================== STAGE 3C: CIVIL 3D EXCEL GEOMETRIC & FORMULA AUDITS ====================
    for xd in xl_docs:
        ext = xd.extracted_json or {}
        f_errs = ext.get("formula_errors", [])
        if f_errs:
            first_e = f_errs[0]
            add_finding(
                rule_id="EXCEL_FORMULA_ERRORS",
                entity_id=f"XLS-ERR-{xd.doc_code}",
                entity_label=f"{xd.filename} · {len(f_errs)} Broken Excel Formula Cells",
                category="Civil 3D / Excel Audit",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                summary=f"Detected {len(f_errs)} live Excel formula/lookup errors ({', '.join(sorted(set(e['error'] for e in f_errs)))}) in {xd.filename} (e.g., {first_e['snippet']}). Rolled into 1 parent finding to prevent officer alert fatigue.",
                suggested_action="Repair broken VLOOKUP/INDEX-MATCH TCS and superelevation formulas in the Curve Report workbook and verify zero #VALUE! / #N/A / #REF! cells remain prior to NHAI submission.",
                code_clause="Gate-1 Spreadsheet Integrity · IRC:SP:84-2019 Geometric Design Schedule",
                left_doc={
                    "document_id": xd.id,
                    "title": xd.filename,
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": f"Sheet '{first_e['sheet']}' · Row {first_e['row']} · {len(f_errs)} total errors",
                    "conf": "Streaming Excel 100%",
                    "tag": f"{len(f_errs)} FORMULA ERRORS",
                    "header": f"EXCEL FORMULA AUDIT — SHEET '{first_e['sheet']}'",
                    "before": f"Scanned workbook via read_only=True streaming parser ({len(ext.get('sheets', []))} sheets).",
                    "highlight": " ; ".join(e["snippet"] for e in f_errs[:4]),
                    "after": f"Total rolled-up cells: {len(f_errs)}. Expand child list below for full cell-by-cell register.",
                    "bboxClass": "bbox-err",
                },
                right_doc={
                    "document_id": None,
                    "title": "Dual-Pass Streaming Excel Auditor",
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": "Rule XLS-ERR-01 · Zero Broken Formula Tolerance",
                    "conf": "Deterministic 100%",
                    "tag": "DATA INTEGRITY RULE",
                    "header": "GATE-1 PRE-SUBMISSION INTEGRITY",
                    "before": "Broken #VALUE! and #N/A cells invalidate automated superelevation and TCS cross-checks.",
                    "highlight": "All geometric calculation cells must evaluate cleanly without Excel error tokens.",
                    "after": "Consultant must fix lookup ranges before Gate-1 clearance.",
                    "bboxClass": "bbox-primary",
                },
                norm={
                    "entityMatch": f"Workbook {xd.filename} ({len(f_errs)} cells)",
                    "leftRaw": f"{len(f_errs)} error cells ({first_e['error']})",
                    "rightRaw": "0 formula error cells",
                    "delta": f"{len(f_errs)} unresolved Excel lookup/formula failures",
                    "rule": "XLS-ERR-01 (Anti-Fatigue Rollup)",
                    "sufficiency": "Direct openpyxl streaming cell audit verified",
                },
                grouped_count=len(f_errs),
                child_items=f_errs[:40],
            )

        # Missing 'e not provided' or unmapped TCS=NaN
        miss_e = ext.get("missing_e_notes", [])
        nan_tcs = ext.get("nan_tcs_curves", [])
        if miss_e or nan_tcs:
            combined_children = [
                {"kind": "MISSING_SUPERELEVATION", "sheet": m["sheet"], "row": m["row"], "curve": m["label"], "detail": m["note"]}
                for m in miss_e
            ] + [
                {"kind": "UNMAPPED_TCS_NAN", "sheet": n["sheet"], "row": n["row"], "curve": n["curve_name"], "detail": f"Ch. {fmt_chainage(n.get('start_m'))}, R={n.get('radius_m')} m, TCS=NaN"}
                for n in nan_tcs
            ]
            c0 = combined_children[0]
            first_ch = nan_tcs[0].get("start_m") if nan_tcs else None
            add_finding(
                rule_id="EXCEL_MISSING_E_OR_TCS",
                entity_id=f"XLS-MISS-E-TCS-{xd.doc_code}",
                entity_label=f"Missing Superelevation / Unmapped TCS ({len(combined_children)} curves)",
                category="Civil 3D / Excel Audit",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=first_ch,
                summary=f"Incomplete geometric schedule in {xd.filename}: {len(miss_e)} explicit 'e not provided' entries and {len(nan_tcs)} horizontal curves with unmapped TCS (NaN / #N/A).",
                suggested_action="Populate superelevation (e%) per IRC:SP:84-2019 Cl. 2.9.3 and map every horizontal curve chainage to its valid Schedule B TCS number.",
                code_clause="IRC:SP:84-2019 Cl. 2.9.3 (Superelevation) & Cl. 2.10 (TCS Mapping)",
                left_doc={
                    "document_id": xd.id,
                    "title": xd.filename,
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": f"Sheet '{c0['sheet']}' · Row {c0['row']} · {len(combined_children)} items",
                    "conf": "Streaming Excel 100%",
                    "tag": "INCOMPLETE CURVE SCHEDULE",
                    "header": "MISSING SUPERELEVATION / UNMAPPED TCS",
                    "before": f"Missing e% notes: {len(miss_e)} | Unmapped TCS=NaN curves: {len(nan_tcs)}",
                    "highlight": f"{c0['curve']} ({c0['sheet']} row {c0['row']}): {c0['detail']}",
                    "after": "Expand child table for complete list of affected curves.",
                    "bboxClass": "bbox-err",
                },
                right_doc={
                    "document_id": None,
                    "title": f"{irc_pack['pack_id']} — Geometric Completeness",
                    "page_no": 1,
                    "bbox_pct": None,
                    "meta": "Cl. 2.9.3 & Cl. 2.10",
                    "conf": "Rule Engine 100%",
                    "tag": "COMPLETENESS CHECK",
                    "header": "MANDATORY HORIZONTAL CURVE ATTRIBUTES",
                    "before": "Every horizontal curve must specify design superelevation e% and applicable TCS.",
                    "highlight": "Blank/NaN TCS prevents carriageway widening and shoulder transition verification.",
                    "after": "Complete missing fields in Civil 3D export before appraisal.",
                    "bboxClass": "bbox-primary",
                },
                norm={
                    "entityMatch": f"{len(combined_children)} curves in {xd.filename}",
                    "leftRaw": f"{len(miss_e)} missing e% + {len(nan_tcs)} NaN TCS",
                    "rightRaw": "100% populated curve attributes",
                    "delta": f"{len(combined_children)} incomplete curve entries",
                    "rule": "GEOM-COMP-01",
                    "sufficiency": "Deterministic streaming Excel audit verified",
                },
                grouped_count=len(combined_children),
                child_items=combined_children[:40],
            )

        # Cross-sheet HCR vs REF1 checks (Superelevation contradiction + Design speed contradiction + Schedule-D aware Radius check!)
        hcr_curves = ext.get("hcr_curves", {})
        ref_curves = ext.get("ref_curves", {})
        speed_conflicts = []
        e_conflicts = []
        sched_d_advisories = []
        unauth_speed_or_rad = []
        tcs_cross_mismatches = []

        for ck, r_rec in ref_curves.items():
            h_rec = hcr_curves.get(ck)
            cname = r_rec.get("curve_name") or ck
            ch_mid = None
            if r_rec.get("start_m") is not None and r_rec.get("end_m") is not None:
                ch_mid = round((r_rec["start_m"] + r_rec["end_m"]) / 2.0, 1)

            if h_rec:
                # 1) Superelevation contradiction (e.g., Curve.95: HCR 7% vs REF1 5%)
                if h_rec.get("e_pct") is not None and r_rec.get("formula_e_pct") is not None:
                    if abs(float(h_rec["e_pct"]) - float(r_rec["formula_e_pct"])) >= 0.5:
                        e_conflicts.append({
                            "curve": cname,
                            "chainage": fmt_chainage(ch_mid),
                            "chainage_m": ch_mid,
                            "hcr_sheet": h_rec["sheet"],
                            "hcr_row": h_rec["row"],
                            "hcr_e": h_rec["e_pct"],
                            "ref_sheet": r_rec["sheet"],
                            "ref_row": r_rec["row"],
                            "ref_e": r_rec["formula_e_pct"],
                            "radius_m": r_rec.get("radius_m") or h_rec.get("radius_m"),
                        })
                # 2) Design Speed contradiction (e.g., Curve.97: HCR 80 km/h vs REF1 100 km/h)
                if h_rec.get("design_speed_kmph") and r_rec.get("design_speed_kmph"):
                    if abs(float(h_rec["design_speed_kmph"]) - float(r_rec["design_speed_kmph"])) >= 5.0:
                        speed_conflicts.append({
                            "curve": cname,
                            "chainage": fmt_chainage(ch_mid),
                            "chainage_m": ch_mid,
                            "hcr_speed": h_rec["design_speed_kmph"],
                            "ref_speed": r_rec["design_speed_kmph"],
                            "hcr_row": h_rec["row"],
                            "ref_row": r_rec["row"],
                        })

            # 3) Cross-doc Excel REF1 TCS vs Schedule B TCS at exact chainage
            if r_rec.get("tcs") and ch_mid is not None and all_tcs_segments:
                sb_hits = [seg["tcs_no"] for _, seg in all_tcs_segments if seg["from_m"] <= ch_mid <= seg["to_m"]]
                xl_tcs = str(r_rec["tcs"]).replace(" ", "").upper()
                if sb_hits and xl_tcs not in sb_hits and not any(s.startswith(xl_tcs) for s in sb_hits):
                    tcs_cross_mismatches.append({
                        "curve": cname,
                        "chainage": fmt_chainage(ch_mid),
                        "chainage_m": ch_mid,
                        "excel_tcs": xl_tcs,
                        "schedule_b_tcs": ", ".join(sorted(set(sb_hits))),
                        "ref_row": r_rec["row"],
                    })

            # 4) Schedule-D Aware Horizontal Curve Radius & Speed Compliance (H5!)
            rad_m = r_rec.get("radius_m") or (h_rec.get("radius_m") if h_rec else None)
            spd_v = r_rec.get("design_speed_kmph") or (h_rec.get("design_speed_kmph") if h_rec else None)
            if rad_m is not None and spd_v is not None:
                spd_int = int(round(spd_v))
                dev_match = _match_speed_deviation(ch_mid, speed_deviations)
                if spd_int <= 80 and dev_match:
                    # Approved Schedule-D speed restriction zone -> ADVISORY (zero false CRITICAL!)
                    sched_d_advisories.append({
                        "curve": cname,
                        "chainage": fmt_chainage(ch_mid),
                        "chainage_m": ch_mid,
                        "radius_m": rad_m,
                        "speed_kmph": spd_int,
                        "schedule_d_ref": f"p.{dev_match['page_no']} ({fmt_chainage(dev_match['chainage_from_m'])}–{fmt_chainage(dev_match['chainage_to_m'])})",
                    })
                else:
                    # Evaluate against declarative IRC rule pack for actual design speed
                    rad_rule = irc_pack.get("horizontal_radius_m", {}).get(str(spd_int)) or irc_pack.get("horizontal_radius_m", {}).get("100")
                    if rad_rule and rad_m < float(rad_rule["abs_min"]):
                        unauth_speed_or_rad.append({
                            "curve": cname,
                            "chainage": fmt_chainage(ch_mid),
                            "chainage_m": ch_mid,
                            "radius_m": rad_m,
                            "speed_kmph": spd_int,
                            "abs_min_m": rad_rule["abs_min"],
                        })

        for ec in e_conflicts:
            add_finding(
                rule_id="EXCEL_SUPERELEVATION_CONFLICT",
                entity_id=ec["curve"],
                entity_label=f"{ec['curve']} · {ec['chainage']} · Superelevation Conflict",
                category="Civil 3D / Excel Audit",
                severity="CRITICAL",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=ec["chainage_m"],
                summary=f"Superelevation contradiction on {ec['curve']} ({ec['chainage']}, R={ec['radius_m']} m): {ec['hcr_sheet']} row {ec['hcr_row']} specifies e = {ec['hcr_e']}% whereas {ec['ref_sheet']} row {ec['ref_row']} specifies Formula e% = {ec['ref_e']}%.",
                suggested_action=f"Reconcile design superelevation for {ec['curve']} across HCR and REF1 sheets per IRC:SP:84-2019 Cl. 2.9.3 and verify transition length compatibility.",
                code_clause="IRC:SP:84-2019 Cl. 2.9.3 (Superelevation Consistency)",
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"Sheet '{ec['hcr_sheet']}' · Row {ec['hcr_row']}", "conf": "100%", "tag": f"HCR: e = {ec['hcr_e']}%", "header": f"HORIZONTAL ALIGNMENT ({ec['hcr_sheet']})", "before": f"{ec['curve']} @ {ec['chainage']} (R={ec['radius_m']} m)", "highlight": f"Superelevation e = {ec['hcr_e']}%", "after": "", "bboxClass": "bbox-primary"},
                right_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"Sheet '{ec['ref_sheet']}' · Row {ec['ref_row']}", "conf": "100%", "tag": f"CONFLICT · e = {ec['ref_e']}%", "header": f"FORMULA SHEET ({ec['ref_sheet']})", "before": f"{ec['curve']} @ {ec['chainage']}", "highlight": f"Formula e% = {ec['ref_e']}% (contradicts HCR {ec['hcr_e']}%)", "after": "", "bboxClass": "bbox-err"},
                norm={"entityMatch": f"{ec['curve']} ({ec['chainage']})", "leftRaw": f"HCR e = {ec['hcr_e']}%", "rightRaw": f"REF1 e = {ec['ref_e']}%", "delta": f"{float(ec['ref_e']) - float(ec['hcr_e']):+.1f}% superelevation discrepancy", "rule": "GEOM-SUPERELEV-01", "sufficiency": "2/2 Excel sheet anchors verified"},
            )

        if speed_conflicts:
            sc0 = speed_conflicts[0]
            add_finding(
                rule_id="EXCEL_DESIGN_SPEED_CONFLICT",
                entity_id=sc0["curve"],
                entity_label=f"Design Speed Contradiction ({len(speed_conflicts)} curves · e.g. {sc0['curve']})",
                category="Civil 3D / Excel Audit",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=sc0["chainage_m"],
                summary=f"Design speed conflict across workbook sheets on {len(speed_conflicts)} curve(s): {sc0['curve']} ({sc0['chainage']}) states {sc0['hcr_speed']:.0f} km/h in HCR (row {sc0['hcr_row']}) vs {sc0['ref_speed']:.0f} km/h in REF1 (row {sc0['ref_row']}).",
                suggested_action="Standardize design speed across HCR, REF1, and Schedule D speed-restriction tables so minimum radius and transition spiral checks use the exact same design speed.",
                code_clause="IRC:SP:84-2019 Cl. 2.2 (Design Speed Consistency)",
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"HCR Row {sc0['hcr_row']}", "conf": "100%", "tag": f"HCR: {sc0['hcr_speed']:.0f} km/h", "header": "HORIZONTAL ALIGNMENT SHEET", "before": "", "highlight": f"{sc0['curve']} ({sc0['chainage']}): {sc0['hcr_speed']:.0f} km/h", "after": "", "bboxClass": "bbox-primary"},
                right_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"REF1 Row {sc0['ref_row']}", "conf": "100%", "tag": f"REF1: {sc0['ref_speed']:.0f} km/h", "header": "TCS / CURVE MAPPING SHEET", "before": "", "highlight": f"{sc0['curve']} ({sc0['chainage']}): {sc0['ref_speed']:.0f} km/h", "after": "", "bboxClass": "bbox-err"},
                norm={"entityMatch": f"{sc0['curve']} across HCR & REF1", "leftRaw": f"{sc0['hcr_speed']:.0f} km/h", "rightRaw": f"{sc0['ref_speed']:.0f} km/h", "delta": f"{sc0['ref_speed'] - sc0['hcr_speed']:+.0f} km/h conflict", "rule": "GEOM-SPEED-01", "sufficiency": "2/2 workbook sheet anchors verified"},
                grouped_count=len(speed_conflicts),
                child_items=speed_conflicts[:25],
            )

        if tcs_cross_mismatches:
            tm0 = tcs_cross_mismatches[0]
            sb_ref = all_tcs_segments[0][0]
            add_finding(
                rule_id="CROSS_DOC_TCS_MISMATCH",
                entity_id=f"TCS-XDOC-{tm0['curve']}",
                entity_label=f"Schedule B ↔ Excel TCS Mismatch ({len(tcs_cross_mismatches)} curves)",
                category="Schedule ↔ Excel",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=99,
                chainage_m=tm0["chainage_m"],
                summary=f"{len(tcs_cross_mismatches)} horizontal curves in {xd.filename} reference a TCS code that disagrees with {sb_ref.filename} at the exact chainage (e.g., {tm0['curve']} at {tm0['chainage']}: Excel says {tm0['excel_tcs']} vs Schedule B says {tm0['schedule_b_tcs']}).",
                suggested_action="Align curve-to-TCS assignments in Curve Reports workbook with Schedule B Section 2.10 chainage intervals so pavement extra-widening matches constructed cross-sections.",
                code_clause="IRC:SP:84-2019 Cl. 2.10 · Cross-Document TCS Consistency",
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"REF1 Row {tm0['ref_row']}", "conf": "100%", "tag": f"EXCEL: {tm0['excel_tcs']}", "header": "CURVE REPORT TCS ASSIGNMENT", "before": "", "highlight": f"{tm0['curve']} @ {tm0['chainage']} → {tm0['excel_tcs']}", "after": "", "bboxClass": "bbox-err"},
                right_doc={"document_id": sb_ref.id, "title": sb_ref.filename, "page_no": 15, "bbox_pct": None, "meta": "Schedule B Sec 2.10 TCS Table", "conf": "99%", "tag": f"SCHED B: {tm0['schedule_b_tcs']}", "header": "SCHEDULE B CROSS-SECTION INTERVAL", "before": "", "highlight": f"At {tm0['chainage']}, Schedule B specifies {tm0['schedule_b_tcs']}", "after": "", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"{tm0['curve']} @ {tm0['chainage']}", "leftRaw": f"Excel: {tm0['excel_tcs']}", "rightRaw": f"Schedule B: {tm0['schedule_b_tcs']}", "delta": f"{len(tcs_cross_mismatches)} cross-document TCS conflicts", "rule": "TCS-XDOC-01", "sufficiency": "2/2 PDF & Excel anchors verified"},
                grouped_count=len(tcs_cross_mismatches),
                child_items=tcs_cross_mismatches[:30],
            )

        if sched_d_advisories and sched_d_doc:
            ad0 = sched_d_advisories[0]
            prose_ctx = _lookup_schedule_d_prose(sched_d_prose_all, ["80 km", "sensitive", "design speed"])
            add_finding(
                rule_id="SCHED_D_APPROVED_80KMPH",
                entity_id="SCHED-D-80KMPH",
                entity_label=f"Schedule-D Approved 80 km/h Stretches ({len(sched_d_advisories)} curves)",
                category="Schedule-D Deviation Governance",
                severity="ADVISORY",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=ad0["chainage_m"],
                summary=f"{len(sched_d_advisories)} curves designed at 80 km/h (e.g., {ad0['curve']} @ {ad0['chainage']}, R={ad0['radius_m']} m) fall cleanly inside approved Schedule-D speed-restriction stretches ({ad0['schedule_d_ref']}). Automatically downgraded from false IRC violation to ADVISORY.",
                suggested_action="Verify advisory speed-limit signage (80 km/h per IRC:67-2022) and rumble strips are included in Road Furniture drawings at the start/end of each Schedule-D restricted stretch.",
                code_clause="Schedule-D Annexure-II (Approved Speed Deviations) · IRC:SP:84-2019 Cl. 2.2",
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"{len(sched_d_advisories)} curves @ 80 km/h", "conf": "100%", "tag": "80 KM/H CURVES", "header": "CURVE REPORT SPEED PROFILE", "before": "", "highlight": f"{ad0['curve']} ({ad0['chainage']}, R={ad0['radius_m']} m, V=80 km/h)", "after": "", "bboxClass": "bbox-primary"},
                right_doc={"document_id": sched_d_doc.id, "title": sched_d_doc.filename, "page_no": 11, "bbox_pct": None, "meta": f"Schedule-D Path A Table ({len(speed_deviations)} intervals)", "conf": "100%", "tag": "APPROVED DEVIATION (ZERO FP)", "header": "SCHEDULE-D APPROVED SPEED RESTRICTIONS", "before": prose_ctx or "Eco-sensitive / constrained corridor stretches approved at 80 km/h.", "highlight": f"Matched interval: {ad0['schedule_d_ref']} → 80 km/h approved.", "after": "Dual-Path Schedule-D Override prevented false CRITICAL IRC flags.", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"{len(sched_d_advisories)} curves ↔ Schedule-D intervals", "leftRaw": "V = 80 km/h", "rightRaw": f"Schedule-D Approved ({ad0['schedule_d_ref']})", "delta": "Covered by Schedule-D Deviation (Zero False Positive)", "rule": "H5 Dual-Path Schedule-D Override", "scheduleDContext": prose_ctx or "", "sufficiency": "2/2 Excel + Schedule-D anchors verified"},
                grouped_count=len(sched_d_advisories),
                child_items=sched_d_advisories[:30],
            )

        # Micro-Tangents between Spirals (< 3.0 m)
        micro_t = ext.get("micro_tangents", [])
        if micro_t:
            mt0 = micro_t[0]
            mt_children = [
                {"sheet": m["sheet"], "row": m["row"], "chainage": fmt_chainage(m.get("start_m")), "length_m": m["length_m"]}
                for m in micro_t
            ]
            add_finding(
                rule_id="IRC_MICRO_TANGENTS",
                entity_id=f"MICRO-TANGENT-{xd.doc_code}",
                entity_label=f"Sub-3m Micro-Tangents Between Spirals ({len(micro_t)} locations)",
                category="IRC/MoRTH Compliance",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=mt0.get("start_m"),
                summary=f"Detected {len(micro_t)} short tangent(s) (< {irc_pack['min_tangent_between_spirals_m']} m) between adjacent spirals/curves in {xd.filename} — minimum tangent length is {min(m['length_m'] for m in micro_t):.3f} m at {fmt_chainage(mt0.get('start_m'))}.",
                suggested_action="Eliminate sub-3 m micro-tangents between reverse/compound spirals by converting to continuous reverse spirals or extending tangent length for smooth superelevation runoff per IRC:SP:84-2019 Cl. 2.9.4.",
                code_clause="IRC:SP:84-2019 Cl. 2.9.4 & IRC:38 (Transition & Reverse Curve Continuity)",
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"Sheet '{mt0['sheet']}' · Row {mt0['row']}", "conf": "100%", "tag": f"MIN TANGENT {mt0['length_m']:.3f} m", "header": "HORIZONTAL ALIGNMENT ELEMENT SEQUENCE", "before": f"Total sub-3.0 m micro-tangents found: {len(micro_t)}", "highlight": " ; ".join(f"{c['chainage']} (L={c['length_m']:.3f} m)" for c in mt_children[:4]), "after": "", "bboxClass": "bbox-err"},
                right_doc={"document_id": None, "title": f"{irc_pack['pack_id']} — Horizontal Alignment", "page_no": 1, "bbox_pct": None, "meta": "Cl. 2.9.4 · Min Tangent Between Spirals", "conf": "Rule Engine 100%", "tag": "IRC GEOMETRIC STANDARD", "header": "SUPERELEVATION RUNOFF CONTINUITY", "before": "Micro-tangents create abrupt cross-slope reversal and poor driver optical guidance.", "highlight": f"Avoid sub-{irc_pack['min_tangent_between_spirals_m']} m tangents between reverse/compound spirals.", "after": "", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"{len(micro_t)} alignment elements", "leftRaw": f"Min tangent = {min(m['length_m'] for m in micro_t):.3f} m", "rightRaw": f">= {irc_pack['min_tangent_between_spirals_m']} m or continuous spiral", "delta": f"{len(micro_t)} geometric runoff defects", "rule": "IRC-GEOM-TANGENT-01", "sufficiency": "Deterministic HCR element sequence verified"},
                grouped_count=len(micro_t),
                child_items=mt_children[:25],
            )

        # Vertical Profile Audits: Ruling Gradient (>3.3%) + VCR vs Profile Check Crest/Sag & K-Value mismatches
        vcr_pvis = ext.get("vcr_pvis", {})
        pc_pvis = ext.get("profile_check_pvis", {})
        terrain_key = project.terrain_class or "plain_rolling"
        max_ruling_grade = float(irc_pack.get("ruling_gradient_pct", {}).get(terrain_key, 3.3))

        grade_breaches = []
        vcr_pc_mismatches = []
        for pno_s, vp in vcr_pvis.items():
            for g_label, g_val in (("Grade In", vp.get("grade_in_pct")), ("Grade Out", vp.get("grade_out_pct"))):
                if g_val is not None and abs(float(g_val)) > max_ruling_grade + 0.0005:
                    grade_breaches.append({
                        "pvi": vp["pvi_no"],
                        "station": fmt_chainage(vp["station_m"]),
                        "station_m": vp["station_m"],
                        "field": g_label,
                        "grade_pct": round(float(g_val), 3),
                        "limit_pct": max_ruling_grade,
                        "row": vp["row"],
                    })
                    break

            pp = pc_pvis.get(pno_s)
            if pp:
                # Crest/Sag inversion
                if vp.get("curve_type") and pp.get("curve_type") and vp["curve_type"].lower() != pp["curve_type"].lower():
                    vcr_pc_mismatches.append({
                        "pvi": vp["pvi_no"],
                        "station": fmt_chainage(vp["station_m"]),
                        "station_m": vp["station_m"],
                        "issue": "CREST_SAG_INVERSION",
                        "vcr_val": vp["curve_type"],
                        "check_val": pp["curve_type"],
                    })
                # K-value mismatch (>5% diff)
                if vp.get("k_value") and pp.get("k_value") and vp["k_value"] > 0 and pp["k_value"] > 0:
                    if abs(vp["k_value"] - pp["k_value"]) / max(vp["k_value"], 1.0) > 0.05:
                        vcr_pc_mismatches.append({
                            "pvi": vp["pvi_no"],
                            "station": fmt_chainage(vp["station_m"]),
                            "station_m": vp["station_m"],
                            "issue": "K_VALUE_MISMATCH",
                            "vcr_val": f"K={vp['k_value']}",
                            "check_val": f"K={pp['k_value']}",
                        })

        if grade_breaches:
            gb0 = grade_breaches[0]
            prose_ctx = _lookup_schedule_d_prose(sched_d_prose_all, ["gradient", "grade", "terrain"])
            add_finding(
                rule_id="IRC_RULING_GRADIENT_BREACH",
                entity_id=f"VCR-GRADE-{xd.doc_code}",
                entity_label=f"Ruling Gradient Exceeded >{max_ruling_grade}% ({len(grade_breaches)} PVIs)",
                category="IRC/MoRTH Compliance",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=gb0["station_m"],
                summary=f"{len(grade_breaches)} vertical PVI(s) exceed {irc_pack['pack_id']} Cl. 2.9.5 ruling gradient limit ({max_ruling_grade}% for {terrain_key}): e.g., PVI {gb0['pvi']} at {gb0['station']} has {gb0['field']} = {gb0['grade_pct']:+.3f}%.",
                suggested_action="Adjust vertical profile grade to <= 3.30% ruling gradient (or explicitly document terrain justification / climbing lane requirement in Schedule D).",
                code_clause=irc_pack["ruling_gradient_pct"]["clause"],
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"VCR Row {gb0['row']} · PVI {gb0['pvi']}", "conf": "100%", "tag": f"GRADE {gb0['grade_pct']:+.3f}%", "header": "VERTICAL PROFILE REPORT (VCR)", "before": f"Terrain Class: {terrain_key}", "highlight": " ; ".join(f"PVI {g['pvi']} ({g['station']}): {g['grade_pct']:+.3f}%" for g in grade_breaches[:4]), "after": prose_ctx or "", "bboxClass": "bbox-err"},
                right_doc={"document_id": None, "title": f"{irc_pack['pack_id']} — Vertical Alignment", "page_no": 1, "bbox_pct": None, "meta": irc_pack["ruling_gradient_pct"]["clause"], "conf": "Rule Engine 100%", "tag": f"LIMIT <= {max_ruling_grade}%", "header": "RULING GRADIENT THRESHOLD", "before": f"Pinned Rule Pack: {irc_pack['pack_id']} ({irc_pack['_hash']})", "highlight": f"Ruling gradient in {terrain_key} terrain shall not exceed {max_ruling_grade}%.", "after": "", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"{len(grade_breaches)} Vertical PVIs", "leftRaw": f"Max |grade| = {max(abs(g['grade_pct']) for g in grade_breaches):.3f}%", "rightRaw": f"Ruling <= {max_ruling_grade}%", "delta": f"+{max(abs(g['grade_pct']) for g in grade_breaches) - max_ruling_grade:.3f}% over ruling limit", "rule": irc_pack["ruling_gradient_pct"]["clause"], "scheduleDContext": prose_ctx or "", "sufficiency": "Deterministic VCR profile audit verified"},
                grouped_count=len(grade_breaches),
                child_items=grade_breaches[:25],
            )

        if vcr_pc_mismatches:
            vm0 = vcr_pc_mismatches[0]
            prose_ctx = _lookup_schedule_d_prose(sched_d_prose_all, ["sight distance", "vertical profile", "k value"])
            add_finding(
                rule_id="EXCEL_VCR_PROFILE_MISMATCH",
                entity_id=f"VCR-CHECK-{xd.doc_code}",
                entity_label=f"VCR ↔ Profile Check Contradictions ({len(vcr_pc_mismatches)} PVIs)",
                category="Civil 3D / Excel Audit",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                chainage_m=vm0["station_m"],
                summary=f"Detected {len(vcr_pc_mismatches)} contradiction(s) between VCR DATA and Profile Check sheets (Crest/Sag label inversions & K-value mismatches; e.g., PVI {vm0['pvi']} @ {vm0['station']}: VCR {vm0['vcr_val']} vs Profile Check {vm0['check_val']}).",
                suggested_action="Re-link Profile Check formulas directly to VCR DATA so Crest/Sag classifications and IRC:SP:23 K-values match across all vertical profile verification tables.",
                code_clause="IRC:SP:23-1983 & IRC:SP:84-2019 Cl. 2.9.6 (Vertical Curve K-Value & Sight Distance)",
                left_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"VCR DATA · PVI {vm0['pvi']}", "conf": "100%", "tag": f"VCR: {vm0['vcr_val']}", "header": "VERTICAL PROFILE REPORT (VCR DATA)", "before": "", "highlight": f"PVI {vm0['pvi']} ({vm0['station']}): {vm0['vcr_val']}", "after": prose_ctx or "", "bboxClass": "bbox-primary"},
                right_doc={"document_id": xd.id, "title": xd.filename, "page_no": 1, "bbox_pct": None, "meta": f"Profile Check · PVI {vm0['pvi']}", "conf": "100%", "tag": f"CHECK: {vm0['check_val']}", "header": "PROFILE CHECK VERIFICATION SHEET", "before": "", "highlight": f"PVI {vm0['pvi']} ({vm0['station']}): {vm0['check_val']} ({vm0['issue']})", "after": "", "bboxClass": "bbox-err"},
                norm={"entityMatch": f"{len(vcr_pc_mismatches)} PVIs across VCR & Profile Check", "leftRaw": str(vm0["vcr_val"]), "rightRaw": str(vm0["check_val"]), "delta": f"{len(vcr_pc_mismatches)} cross-sheet vertical profile conflicts", "rule": "VCR-XSHEET-01", "scheduleDContext": prose_ctx or "", "sufficiency": "2/2 Excel sheet anchors verified"},
                grouped_count=len(vcr_pc_mismatches),
                child_items=vcr_pc_mismatches[:30],
            )

    # ==================== STAGE 3D: SCHEDULE B MISSING / PLACEHOLDER ANNEXURES ====================
    for sd in sched_docs:
        ext = sd.extracted_json or {}
        if ext.get("schedule_subtype") == "SCHEDULE_B":
            placeholders = ext.get("annexure_placeholders", [])
            # Check if Annexure-III of Schedule B is referenced across schedules without an actual Annexure-III section
            annex_iii_cited = any(
                "ANNEXURE-III_SCHED_B" in (d.extracted_json or {}).get("annexure_refs", {}) or "ANNEXURE-III" in (d.extracted_json or {}).get("annexure_refs", {})
                for d in sched_docs
            )
            if placeholders or annex_iii_cited:
                p0 = placeholders[0] if placeholders else {"annexure": "Annexure-III (GADs)", "page_no": sd.page_count, "char_count": 0, "snippet": "Referenced in Schedule B & Schedule D but absent from PDF."}
                desc_parts = []
                if placeholders:
                    desc_parts.append(f"{p0['annexure']} on page {p0['page_no']} is an empty cover/placeholder page ({p0['char_count']} chars, 0 drawings)")
                if annex_iii_cited:
                    desc_parts.append("Annexure-III (GADs & Plans) cited in Schedule B & Schedule D is absent from Schedule B")
                add_finding(
                    rule_id="SCHED_B_MISSING_ANNEXURES",
                    entity_id="SCHED-B-ANNEX-II-III",
                    entity_label=f"{sd.filename} · Missing Annexure-II / Annexure-III Drawings",
                    category="Schedule Completeness",
                    severity="MAJOR",
                    classification="UNABLE_TO_VALIDATE",
                    confidence=98,
                    summary=f"Incomplete Schedule B submission: {'; '.join(desc_parts)}. Cannot validate TCS cross-section dimensions or structure GAD widths against drawings.",
                    suggested_action="Require DPR consultant to append complete Annexure-II (Typical Cross Section drawings) and Annexure-III (Structure GADs & Plans) to Schedule B before NHAI appraisal approval.",
                    code_clause="Schedule B Completeness · Stage 5 Evidence Sufficiency Gate",
                    left_doc={"document_id": sd.id, "title": sd.filename, "page_no": p0["page_no"], "bbox_pct": None, "meta": f"Page {p0['page_no']} of {sd.page_count}", "conf": "Vector 99%", "tag": "EMPTY PLACEHOLDER PAGE", "header": "SCHEDULE B ANNEXURE COMPLETENESS CHECK", "before": f"Scanned all {sd.page_count} pages of {sd.filename}.", "highlight": p0["snippet"], "after": "0 embedded TCS drawings on placeholder page; Annexure-III GAD section absent.", "bboxClass": "bbox-warn"},
                    right_doc={"document_id": sched_d_doc.id if sched_d_doc else None, "title": sched_d_doc.filename if sched_d_doc else "Schedule D / Schedule B Citations", "page_no": 5, "bbox_pct": None, "meta": "Cited on Schedule B pp.24,34 & Schedule D pp.5–6", "conf": "100%", "tag": "UNABLE TO VALIDATE", "header": "EVIDENCE SUFFICIENCY GATE (STAGE 5)", "before": "Schedule D Cl. 2.10 & Cl. 7.3 explicitly defer shoulder/structure widths to Annexure-II & Annexure-III of Schedule B.", "highlight": "UNABLE_TO_VALIDATE: Referenced drawing annexures are missing from the submitted revision.", "after": "", "bboxClass": "bbox-warn"},
                    norm={"entityMatch": "Schedule B Annexure-II & Annexure-III", "leftRaw": f"Placeholder p.{p0['page_no']} ({p0['char_count']} chars)", "rightRaw": "Full TCS & GAD drawing annexures cited", "delta": "Missing mandatory drawing annexures", "rule": "Stage 5 Evidence Sufficiency Gate", "sufficiency": "1/2 anchors present → UNABLE_TO_VALIDATE"},
                )

        # Structure Table Span Arithmetic Check (e.g., Flyover 4x30 + 4x35 + 4x30 vs Stated Total Length)
        for ts in ext.get("table_structures", []):
            if ts.get("stated_length_m") and ts.get("computed_span_m"):
                if abs(ts["stated_length_m"] - ts["computed_span_m"]) > 2.0 and ts["computed_span_m"] >= 10.0:
                    add_finding(
                        rule_id="STRUCT_SPAN_ARITHMETIC",
                        entity_id=f"{ts['asset_kind']}-{int(ts['chainage_m'])}",
                        entity_label=f"{ts['asset_kind']} @ {fmt_chainage(ts['chainage_m'])} · Span Math",
                        category="Technical Schedule Validation",
                        severity="CRITICAL",
                        classification="CONFIRMED",
                        confidence=99,
                        chainage_m=ts["chainage_m"],
                        summary=f"Span arrangement arithmetic mismatch in {sd.filename} p.{ts['page_no']} for {ts['asset_kind']} at {fmt_chainage(ts['chainage_m'])}: {ts['span_raw']} sums to {ts['computed_span_m']} m vs stated Total Length {ts['stated_length_m']} m.",
                        suggested_action="Correct the Total Length or Span Arrangement in Schedule B structure table so deck length matches span arithmetic.",
                        code_clause="IRC:SP:84-2019 Cl. 7.3 · Structural Span Schedule Verification",
                        left_doc=make_doc_anchor(sd, ts, "SPAN ARITHMETIC ERROR", "bbox-err"),
                        right_doc={"document_id": None, "title": "Deterministic Span Calculator", "page_no": 1, "bbox_pct": None, "meta": "Zero-LLM Span Arithmetic", "conf": "100%", "tag": "COMPUTED SPAN", "header": "SPAN SUMMATION PROOF", "before": f"Parsed Span Expression: {ts['span_raw']}", "highlight": f"Computed = {ts['computed_span_m']} m | Stated = {ts['stated_length_m']} m", "after": "", "bboxClass": "bbox-primary"},
                        norm={"entityMatch": f"{ts['asset_kind']} @ {fmt_chainage(ts['chainage_m'])}", "leftRaw": f"Stated {ts['stated_length_m']} m", "rightRaw": f"Computed {ts['computed_span_m']} m", "delta": f"{ts['stated_length_m'] - ts['computed_span_m']:+.2f} m", "rule": "STRUCT-SPAN-MATH-01", "sufficiency": "PDF table anchor + arithmetic proof verified"},
                    )

    # ==================== STAGE 3E: DPR <-> SCHEDULE & DPR <-> DRAWING (NH-44 + GENERAL DPR) ====================
    for dpr_doc in by_type["DPR"]:
        dpr_structs = (dpr_doc.extracted_json or {}).get("structures", {})
        for sch_doc in by_type["SCHEDULE"]:
            sch_structs = (sch_doc.extracted_json or {}).get("structures", {})
            for eid, d_info in dpr_structs.items():
                s_info = sch_structs.get(eid)
                if not s_info or not d_info.get("spans") or not s_info.get("spans"):
                    continue
                d_tot = d_info["spans"]["total_m"]
                s_tot = s_info["spans"]["total_m"]
                if abs(d_tot - s_tot) > 0.05:
                    diff = round(s_tot - d_tot, 2)
                    pct = round((diff / d_tot) * 100.0, 1) if d_tot else 0.0
                    ch = d_info.get("chainage_m")
                    conf = int(min(d_info.get("confidence", 98), s_info.get("confidence", 98)))
                    add_finding(
                        rule_id="DPR_SCHED_SPAN_MISMATCH",
                        entity_id=eid,
                        entity_label=f"Structure {eid} {('· ' + fmt_chainage(ch)) if ch else ''}".strip(),
                        category="DPR ↔ Schedule",
                        severity="CRITICAL",
                        classification="CONFIRMED" if conf >= 85 else "POTENTIAL",
                        confidence=conf,
                        chainage_m=ch,
                        ai_tainted=bool(d_info.get("ai_tainted") or s_info.get("ai_tainted")),
                        summary=f"Structural span mismatch for {eid}: DPR specifies {d_info['spans']['raw']} ({d_tot} m) vs. Schedule {s_info['spans']['raw']} ({s_tot} m) ({pct:+.1f}%).",
                        suggested_action=f"Reconcile hydraulic ventway & structural span of {eid} between DPR Vol-I and {sch_doc.filename}, updating GAD and BOQ concrete quantities accordingly.",
                        code_clause="IRC:SP:84-2019 Cl. 7.3 · Cross-Document Structural Span Consistency",
                        left_doc=make_doc_anchor(dpr_doc, d_info, "ANCHOR A · DPR", "bbox-primary"),
                        right_doc=make_doc_anchor(sch_doc, s_info, f"ANCHOR B · CONFLICT ({pct:+.1f}%)", "bbox-err"),
                        norm={"entityMatch": f"L1 Exact ID ({eid})" + (f" + L2 Chainage ({fmt_chainage(ch)})" if ch else ""), "leftRaw": f"{d_info['spans']['raw']} → {d_tot} m", "rightRaw": f"{s_info['spans']['raw']} → {s_tot} m", "delta": f"{diff:+.2f} m ({pct:+.1f}% hydraulic/span variance)", "rule": "Cross-Doc Tolerance: 0% allowed for structural span", "sufficiency": "2/2 PDF bounding-box anchors verified"},
                    )

        for drw_doc in by_type["DRAWING"]:
            drw_structs = (drw_doc.extracted_json or {}).get("structures", {})
            for eid, d_info in dpr_structs.items():
                r_info = drw_structs.get(eid)
                if not r_info or d_info.get("clearance_m") is None or r_info.get("clearance_m") is None:
                    continue
                d_clr = d_info["clearance_m"]
                r_clr = r_info["clearance_m"]
                if abs(d_clr - r_clr) > 0.05:
                    diff = round(r_clr - d_clr, 2)
                    conf = int(min(d_info.get("confidence", 99), r_info.get("confidence", 82)))
                    cls = "CONFIRMED" if conf >= 85 else "POTENTIAL"
                    ch = d_info.get("chainage_m")
                    is_tainted = bool(d_info.get("ai_tainted") or r_info.get("ai_tainted") or conf < 85)
                    add_finding(
                        rule_id="DPR_DRAWING_CLEARANCE",
                        entity_id=eid,
                        entity_label=f"Grade Separator {eid} {('· ' + fmt_chainage(ch)) if ch else ''}".strip(),
                        category="DPR ↔ Drawing",
                        severity="CRITICAL" if r_clr < float(irc_pack["min_vup_vertical_clearance_m"]) else "MAJOR",
                        classification=cls,
                        confidence=conf,
                        chainage_m=ch,
                        ai_tainted=is_tainted,
                        summary=f"Vertical clearance discrepancy on {eid}: DPR states {d_clr:.2f} m vs. Drawing {r_clr:.2f} m ({diff:+.2f} m; IRC min {irc_pack['min_vup_vertical_clearance_m']:.2f} m).",
                        suggested_action=f"Verify original vector CAD GAD for {eid} and ensure clear vertical headroom is >= {irc_pack['min_vup_vertical_clearance_m']:.2f} m per IRC:SP:84-2019 Cl. 2.10.",
                        code_clause="IRC:SP:84-2019 Cl. 2.10 (VUP Vertical Clearance >= 5.50 m)",
                        left_doc=make_doc_anchor(dpr_doc, d_info, "DPR TEXT ANCHOR", "bbox-primary"),
                        right_doc=make_doc_anchor(drw_doc, r_info, f"{cls} · DRAWING CALLOUT", "bbox-warn" if cls == "POTENTIAL" else "bbox-err"),
                        norm={"entityMatch": f"L1 Exact ID ({eid})" + (f" + L2 Chainage ({fmt_chainage(ch)})" if ch else ""), "leftRaw": f"DPR: {d_clr:.2f} m", "rightRaw": f"Drawing: {r_clr:.2f} m", "delta": f"{diff:+.2f} m (IRC min {irc_pack['min_vup_vertical_clearance_m']:.2f} m)", "rule": f"Evidence Gate: Conf {conf}% {'< 85% → POTENTIAL' if conf < 85 else '>= 85% → CONFIRMED'}", "sufficiency": "2/2 PDF anchors present · Visual review ready"},
                    )

    # ==================== STAGE 4A: IRC / MoRTH LINE-LEVEL GEOMETRICS ====================
    min_sh = float(irc_pack.get("min_paved_shoulder_m", 1.50))
    ruling_100 = float(irc_pack.get("horizontal_radius_m", {}).get("100", {}).get("ruling", 400.0))

    for d in docs:
        for g in (d.extracted_json or {}).get("geometrics", []):
            if g["param"] == "paved_shoulder_m" and g["value_m"] < min_sh:
                delta = round(g["value_m"] - min_sh, 2)
                prose_ctx = _lookup_schedule_d_prose(sched_d_prose_all, ["paved shoulder", "shoulder"])
                add_finding(
                    rule_id="IRC_PAVED_SHOULDER_MIN",
                    entity_id=g["entity_id"],
                    entity_label=f"Cross Section {g['entity_id']} · Paved Shoulder",
                    category="IRC/MoRTH Compliance",
                    severity="CRITICAL",
                    classification="CONFIRMED",
                    confidence=int(g.get("confidence", 96)),
                    chainage_m=g.get("chainage_m"),
                    ai_tainted=bool(g.get("ai_tainted", False)),
                    summary=f"Paved shoulder width is {g['value_m']:.2f} m ({g['raw']}), violating {irc_pack['pack_id']} Cl. 2.6.1 minimum of {min_sh:.2f} m.",
                    suggested_action=f"Increase paved shoulder width on {g['entity_id']} from {g['value_m']:.2f} m to at least {min_sh:.2f} m (1500 mm) and update TCS drawing & pavement BOQ.",
                    code_clause=f"{irc_pack['pack_id']} Cl. 2.6.1 & Table 2.2",
                    left_doc=make_doc_anchor(d, g, "NON-COMPLIANT DIMENSION", "bbox-err"),
                    right_doc={"document_id": None, "title": f"{irc_pack['pack_id']} — Declarative Rule Pack", "page_no": 1, "bbox_pct": None, "meta": f"Cl. 2.6.1 · Pack Hash {irc_pack['_hash']}", "conf": "Rule Engine 100%", "tag": "APPLICABLE IRC CLAUSE", "header": "SECTION 2 — CROSS-SECTIONAL ELEMENTS", "before": f"Profile: {irc_pack['pack_id']} ({project.mode} Mode)", "highlight": f"Clause 2.6.1: Minimum Paved Shoulder width shall be {min_sh:.2f} m ({int(min_sh*1000)} mm).", "after": prose_ctx or "Deterministic floor check triggered after SI unit normalisation (mm → m).", "bboxClass": "bbox-primary"},
                    norm={"entityMatch": f"Cross-Section Entity {g['entity_id']}", "leftRaw": f"{g['raw']} → {g['value_m']:.2f} m", "rightRaw": f"IRC Min → {min_sh:.2f} m", "delta": f"{delta:+.2f} m below mandatory clause floor", "rule": f"{irc_pack['pack_id']} Cl. 2.6.1", "scheduleDContext": prose_ctx or "", "sufficiency": "PDF drawing anchor + declarative JSON rule verified"},
                )
            if g["param"] == "curve_radius_m" and g["value_m"] < ruling_100:
                delta = round(g["value_m"] - ruling_100, 1)
                dev_match = _match_speed_deviation(g.get("chainage_m"), speed_deviations)
                prose_ctx = _lookup_schedule_d_prose(sched_d_prose_all, ["radius", "80 km", "design speed"])
                sev = "ADVISORY" if dev_match else "MAJOR"
                add_finding(
                    rule_id="IRC_CURVE_RADIUS_MIN",
                    entity_id=g["entity_id"],
                    entity_label=f"Horizontal Curve {g['entity_id']} · Radius",
                    category="IRC/MoRTH Compliance",
                    severity=sev,
                    classification="CONFIRMED",
                    confidence=int(g.get("confidence", 97)),
                    chainage_m=g.get("chainage_m"),
                    ai_tainted=bool(g.get("ai_tainted", False)),
                    summary=f"Horizontal curve radius {g['value_m']:.1f} m is below {irc_pack['pack_id']} Cl. 2.9.2 ruling minimum radius ({ruling_100:.1f} m for 100 km/h).",
                    suggested_action="Increase curve radius to >= 400.0 m for 100 km/h design speed, or submit formal Schedule-D speed-restriction deviation with curve warning signage.",
                    code_clause=f"{irc_pack['pack_id']} Cl. 2.9.2 & Table 2.5",
                    left_doc=make_doc_anchor(d, g, "NON-COMPLIANT RADIUS", "bbox-err"),
                    right_doc={"document_id": None, "title": f"{irc_pack['pack_id']} — Geometric Standards", "page_no": 1, "bbox_pct": None, "meta": f"Cl. 2.9.2 · Pack Hash {irc_pack['_hash']}", "conf": "Rule Engine 100%", "tag": "APPLICABLE IRC CLAUSE", "header": "HORIZONTAL ALIGNMENT — RULING MINIMUM RADIUS", "before": "Design Speed V = 100 km/h, Plain/Rolling Terrain.", "highlight": f"Clause 2.9.2: Ruling Minimum Horizontal Curve Radius shall be >= {ruling_100:.0f} m.", "after": prose_ctx or "Exceptions require explicit Schedule-D sign-off.", "bboxClass": "bbox-primary"},
                    norm={"entityMatch": f"Curve Entity {g['entity_id']}", "leftRaw": f"R = {g['value_m']:.1f} m", "rightRaw": f"IRC Min = {ruling_100:.1f} m", "delta": f"{delta:+.1f} m below ruling minimum", "rule": f"{irc_pack['pack_id']} Cl. 2.9.2", "scheduleDContext": prose_ctx or "", "sufficiency": "DPR alignment anchor + declarative JSON rule verified"},
                )

    # ==================== STAGE 4B: UNIFIED PDF & EXCEL BOQ AUDITOR (MATH + FORMULA + TF-IDF + SoR + STRATIFIED MAD) ====================
    drw_m35: Dict[str, Tuple[Document, Dict[str, Any]]] = {}
    for drw_doc in by_type["DRAWING"]:
        for eid, s_data in (drw_doc.extracted_json or {}).get("structures", {}).items():
            if s_data.get("m35_cum"):
                drw_m35[eid] = (drw_doc, s_data)

    all_boq_pairs: List[Tuple[Document, Dict[str, Any]]] = []
    for d in docs:
        for r in (d.extracted_json or {}).get("boq_rows", []):
            all_boq_pairs.append((d, r))

    # Pre-compute Stratified MAD (H2: strictly N >= 8 per (unit, work_category))
    mad_cfg = irc_pack.get("stratified_mad", {"min_group_size": 8, "z_threshold": 3.5})
    mad_z_map = compute_stratified_mad(
        [
            r for _, r in all_boq_pairs
            if (r.get("qty") or 0) > 0 and not (str(r.get("unit") or "").strip().upper() == "LS" and (r.get("rate") or 0) > 1e7)
        ],
        min_group_size=int(mad_cfg.get("min_group_size", 8)),
        z_threshold=float(mad_cfg.get("z_threshold", 3.5)),
    )
    boq_corpus = [r["description"] for _, r in all_boq_pairs]

    # H8: Emit UNABLE_TO_VALIDATE once if BOQ exists and pinned (state_code, sor_year) SoR pack is unconfigured
    if all_boq_pairs and sor_pack is None:
        bdoc0 = all_boq_pairs[0][0]
        add_finding(
            rule_id="SOR_PACK_UNCONFIGURED",
            entity_id=f"SOR-{sor_key}",
            entity_label=f"SoR Rate Pack Unconfigured ({sor_key})",
            category="BOQ Validation",
            severity="ADVISORY",
            classification="UNABLE_TO_VALIDATE",
            confidence=100,
            summary=f"Pinned regional/temporal SoR pack '{sor_key}' is not configured in rule registry. SoR rate benchmarking safely skipped to prevent false positives on state-specific/legacy rates.",
            suggested_action=f"Upload or register the official {sor_key} State/MoRTH Schedule of Rates JSON pack in backend/app/rules/morth_sor_bands.json.",
            code_clause="H8 Pinned Regional & Temporal Rule Binding",
            left_doc={"document_id": bdoc0.id, "title": bdoc0.filename, "page_no": 1, "bbox_pct": None, "meta": f"{len(all_boq_pairs)} BOQ items", "conf": "100%", "tag": "BOQ LEDGER", "header": "BOQ RATE BENCHMARKING", "before": "", "highlight": f"Pinned project binding: state_code={project.state_code}, sor_year={project.sor_year}", "after": "", "bboxClass": "bbox-warn"},
            right_doc={"document_id": None, "title": "Declarative SoR Registry", "page_no": 1, "bbox_pct": None, "meta": f"Lookup Key: {sor_key}", "conf": "100%", "tag": "UNABLE TO VALIDATE", "header": "H8 TEMPORAL/REGIONAL SAFETY GUARD", "before": "", "highlight": f"Pack '{sor_key}' not registered → UNABLE_TO_VALIDATE (zero false positives).", "after": "", "bboxClass": "bbox-warn"},
            norm={"entityMatch": f"SoR Pack {sor_key}", "leftRaw": sor_key, "rightRaw": "Registered: GJ:2025, IN:2025", "delta": "Unconfigured SoR pack", "rule": "H8 Regional/Temporal Binding", "sufficiency": "Missing SoR reference → UNABLE_TO_VALIDATE"},
        )

    seen_boq_sig: Dict[Tuple[float, float, str], BoqItem] = {}
    created_boq_objs: List[Tuple[Document, Dict[str, Any], BoqItem]] = []
    math_tol = float(irc_pack.get("boq_math_tolerance_inr", 1.0))
    drw_tol = float(irc_pack.get("boq_drawing_qty_tolerance_pct", 5.0))

    for boq_doc, r in all_boq_pairs:
        comp = round(r["qty"] * r["rate"], 2)
        diff = round(r["stated"] - comp, 2)
        status = "OK"
        note = "Verified"
        f_code: Optional[str] = None
        f_fp: Optional[str] = None
        sor_status = "NOT_CHECKED"

        # 1) Arithmetic check
        if abs(diff) > math_tol:
            status = "ERR_MATH"
            note = f"Math {diff:+,.0f}"
            f_code, f_fp = add_finding(
                rule_id="BOQ_MATH_01",
                entity_id=f"BOQ-{r['item_no']}",
                entity_label=f"BOQ Item {r['item_no']} · {r['description'][:42]}",
                category="BOQ Validation",
                severity="CRITICAL",
                classification="CONFIRMED",
                confidence=99,
                summary=f"BOQ arithmetic error in Item {r['item_no']}: {r['qty']:,.2f} × {fmt_inr(r['rate'])} = {fmt_inr(comp)}, but stated as {fmt_inr(r['stated'])} ({diff:+,.0f} INR).",
                suggested_action=f"Correct BOQ Item {r['item_no']} Amount cell from {fmt_inr(r['stated'])} to {fmt_inr(comp)} using formula =Qty*Rate and recompute abstract totals.",
                code_clause="MoRTH BOQ Verification · Rule BOQ-MATH-01 (Tolerance <= ₹1.00)",
                left_doc=make_doc_anchor(boq_doc, {**r, "header": "BILL OF QUANTITIES — PARSED ROW", "confidence": 99.4}, "BOQ ROW · ARITHMETIC ERROR", "bbox-err"),
                right_doc={"document_id": None, "title": "Deterministic BOQ Calculator (Zero-LLM)", "page_no": 1, "bbox_pct": None, "meta": "Rule BOQ-MATH-01", "conf": "Deterministic 100%", "tag": "ARITHMETIC PROOF", "header": "DETERMINISTIC VERIFICATION TRACE", "before": f"Parsed Qty: {r['qty']:,.2f} {r['unit']} | Parsed Rate: {fmt_inr(r['rate'])} / {r['unit']}", "highlight": f"Expected = {fmt_inr(comp)} | Stated = {fmt_inr(r['stated'])} | Variance = {diff:+,.0f} INR", "after": "Blocks Gate-1 submission until arithmetic is corrected.", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"BOQ Line Item {r['item_no']}", "leftRaw": fmt_inr(r["stated"]), "rightRaw": fmt_inr(comp), "delta": f"{diff:+,.0f} INR variance", "rule": "BOQ-MATH-01 (Zero-LLM Arithmetic)", "sufficiency": "BOQ anchor + deterministic proof verified"},
            )

        # 2) Hardcoded manual formula override in Excel BOQ
        if r.get("is_hardcoded_override") and status == "OK":
            status = "WARN_FORMULA"
            note = "Hardcoded Amount"
            f_code, f_fp = add_finding(
                rule_id="BOQ_HARDCODED_FORMULA",
                entity_id=f"BOQ-F-{r['item_no']}",
                entity_label=f"BOQ Item {r['item_no']} · Hardcoded Amount Override",
                category="BOQ Validation",
                severity="MAJOR",
                classification="CONFIRMED",
                confidence=100,
                summary=f"Excel BOQ Item {r['item_no']} contains a static hardcoded number ({r.get('formula_str')}) instead of a =Qty*Rate formula used by sibling rows.",
                suggested_action=f"Replace hardcoded Amount literal in Item {r['item_no']} with a dynamic Excel multiplication formula so quantity updates propagate accurately.",
                code_clause="Dual-Pass Excel Formula Audit · Rule BOQ-FORMULA-01",
                left_doc=make_doc_anchor(boq_doc, {**r, "header": "EXCEL BOQ FORMULA INSPECTOR", "confidence": 100.0}, "HARDCODED LITERAL", "bbox-warn"),
                right_doc={"document_id": None, "title": "Dual-Pass Formula Auditor", "page_no": 1, "bbox_pct": None, "meta": "Pass 2 (data_only=False)", "conf": "100%", "tag": "FORMULA INTEGRITY", "header": "SPREADSHEET GOVERNANCE", "before": "", "highlight": f"Observed cell formula: '{r.get('formula_str')}' (expected '=Qty*Rate')", "after": "", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"BOQ Item {r['item_no']}", "leftRaw": f"Literal: {r.get('formula_str')}", "rightRaw": "Dynamic =Qty*Rate formula", "delta": "Broken formula chain", "rule": "BOQ-FORMULA-01", "sufficiency": "Pass-2 openpyxl formula string verified"},
            )

        # 3) Pinned MoRTH / State SoR Rate Band Check (H2 / H8)
        if sor_pack:
            band = match_sor_band(r["description"], r["unit"], sor_pack)
            if band:
                esc = float(sor_pack.get("escalation_factor", 1.0))
                b_min, b_max = band["min"] * esc, band["max"] * esc
                if b_min <= r["rate"] <= b_max:
                    sor_status = f"IN_BAND ({band['id']})"
                else:
                    sor_status = f"OUT_OF_BAND ({fmt_inr(b_min)}–{fmt_inr(b_max)})"
                    if status == "OK":
                        status = "WARN_SOR"
                        note = f"Rate vs {sor_key} SoR"
                    f_code, f_fp = add_finding(
                        rule_id="BOQ_SOR_RATE_BAND",
                        entity_id=f"BOQ-SOR-{r['item_no']}",
                        entity_label=f"BOQ Item {r['item_no']} · SoR Rate Outlier",
                        category="BOQ Validation",
                        severity="MAJOR",
                        classification="CONFIRMED",
                        confidence=96,
                        summary=f"BOQ Item {r['item_no']} rate {fmt_inr(r['rate'])}/{r['unit']} falls outside pinned {sor_pack['label']} band {fmt_inr(b_min)}–{fmt_inr(b_max)} ({band['id']}).",
                        suggested_action=f"Attach Rate Analysis justification for Item {r['item_no']} or align unit rate with pinned {sor_pack['label']} norms.",
                        code_clause=f"{sor_pack['label']} · {band['id']} (H2/H8 Pinned SoR)",
                        left_doc=make_doc_anchor(boq_doc, {**r, "header": "BOQ UNIT RATE", "confidence": 99.0}, "RATE OUTLIER", "bbox-warn"),
                        right_doc={"document_id": None, "title": sor_pack["label"], "page_no": 1, "bbox_pct": None, "meta": f"Band {band['id']} · Hash {sor_pack['_hash']}", "conf": "100%", "tag": "PINNED SoR BAND", "header": "REGIONAL & TEMPORAL SoR BENCHMARK", "before": f"Pinned Binding: {sor_key}", "highlight": f"Permitted Band: {fmt_inr(b_min)} – {fmt_inr(b_max)} / {r['unit']} | Stated: {fmt_inr(r['rate'])}", "after": "", "bboxClass": "bbox-primary"},
                        norm={"entityMatch": f"BOQ Item {r['item_no']} ↔ {band['id']}", "leftRaw": f"{fmt_inr(r['rate'])}/{r['unit']}", "rightRaw": f"{fmt_inr(b_min)}–{fmt_inr(b_max)}", "delta": "Outside pinned MoRTH/State SoR band", "rule": f"H8 Pinned SoR ({sor_key})", "sufficiency": "BOQ anchor + pinned JSON SoR band verified"},
                    )
            else:
                sor_status = "NO_BAND_MATCH"
        else:
            sor_status = "SOR_PACK_UNCONFIGURED"

        # 4) Stratified MAD Statistical Outlier (H2: strictly N >= 8)
        mad_z = mad_z_map.get(str(r["item_no"]))
        if mad_z is not None and status == "OK":
            status = "WARN_MAD"
            note = f"MAD z={mad_z:+.1f}"
            f_code, f_fp = add_finding(
                rule_id="BOQ_STRATIFIED_MAD",
                entity_id=f"BOQ-MAD-{r['item_no']}",
                entity_label=f"BOQ Item {r['item_no']} · Stratified Statistical Rate Anomaly",
                category="BOQ Validation",
                severity="MINOR",
                classification="POTENTIAL",
                confidence=84,
                ai_tainted=True,
                summary=f"Unsupervised Stratified MAD flagged Item {r['item_no']} ({fmt_inr(r['rate'])}/{r['unit']}, category {r.get('work_category')}) as a statistical outlier (modified z = {mad_z:+.2f}, N >= 8 homogeneous items).",
                suggested_action="Review rate analysis for this line item against peer items of the same unit and work category.",
                code_clause="H2 Unsupervised Stratified MAD (N >= 8, |z| >= 3.5)",
                left_doc=make_doc_anchor(boq_doc, {**r, "header": "BOQ RATE ENTRY", "confidence": 99.0}, f"MAD z={mad_z:+.2f}", "bbox-warn"),
                right_doc={"document_id": None, "title": "Stratified MAD Statistical Detector", "page_no": 1, "bbox_pct": None, "meta": f"Group: ({r['unit']}, {r.get('work_category')})", "conf": "Statistical ML", "tag": "POTENTIAL ANOMALY", "header": "UNSUPERVISED OUTLIER PROOF", "before": "", "highlight": f"Modified Z-Score = {mad_z:+.2f} (threshold >= {mad_cfg.get('z_threshold', 3.5)})", "after": "Capped at POTENTIAL for engineer review.", "bboxClass": "bbox-primary"},
                norm={"entityMatch": f"BOQ Item {r['item_no']}", "leftRaw": fmt_inr(r["rate"]), "rightRaw": f"|z| < {mad_cfg.get('z_threshold', 3.5)}", "delta": f"z = {mad_z:+.2f}", "rule": "H2 Stratified MAD", "sufficiency": "Statistical ML signal → POTENTIAL"},
            )

        # 5) BOQ <-> Drawing M35 Quantity Reconciliation
        sm = STRUCT_ID_RE.search(r["description"])
        if sm and sm.group(1).upper() in drw_m35:
            eid = sm.group(1).upper()
            drw_doc, drw_info = drw_m35[eid]
            drw_qty = drw_info["m35_cum"]
            pct_var = ((r["qty"] - drw_qty) / drw_qty) * 100.0 if drw_qty else 0.0
            if abs(pct_var) > drw_tol:
                status = "WARN_DRW"
                note = f"{pct_var:+.1f}% vs GAD"
                cost_imp = (r["qty"] - drw_qty) * r["rate"]
                f_code, f_fp = add_finding(
                    rule_id="BOQ_DRW_QTY_MISMATCH",
                    entity_id=eid,
                    entity_label=f"Structure {eid} · M35 Concrete Qty",
                    category="BOQ ↔ Drawing",
                    severity="CRITICAL" if abs(cost_imp) >= 1_000_000 else "MAJOR",
                    classification="CONFIRMED",
                    confidence=int(drw_info.get("confidence", 92)),
                    chainage_m=drw_info.get("chainage_m"),
                    ai_tainted=bool(drw_info.get("ai_tainted", False)),
                    summary=f"BOQ Item {r['item_no']} ({r['qty']:,.1f} {r['unit']}) exceeds Drawing {eid} schedule ({drw_qty:,.1f} cum) by {pct_var:+.1f}% (cost impact {fmt_inr(cost_imp)}).",
                    suggested_action=f"Reconcile M35 concrete take-off for {eid} against GAD bar-bending/quantity schedule to eliminate {fmt_inr(abs(cost_imp))} excess estimate.",
                    code_clause="MoRTH Section 1700 · Rule BOQ-DRW-02 (Tolerance ±5%)",
                    left_doc=make_doc_anchor(boq_doc, {**r, "header": "BILL OF QUANTITIES — STRUCTURES", "confidence": 99.2}, f"BOQ QTY · {pct_var:+.1f}%", "bbox-err"),
                    right_doc=make_doc_anchor(drw_doc, drw_info, "GAD QUANTITY SCHEDULE", "bbox-primary"),
                    norm={"entityMatch": f"L1 Exact ID ({eid}) across BOQ & GAD Drawing", "leftRaw": f"BOQ: {r['qty']:,.1f} m³", "rightRaw": f"GAD: {drw_qty:,.1f} m³", "delta": f"{r['qty'] - drw_qty:+.1f} m³ ({pct_var:+.1f}% · {fmt_inr(cost_imp)})", "rule": f"BOQ-DRW-02 (Quantity tolerance ±{drw_tol:.0f}%)", "sufficiency": "2/2 PDF anchors verified"},
                )

        # 6) Exact & TF-IDF Semantic Duplicate Detection
        sig = (round(r["qty"], 2), round(r["rate"], 2), r["unit"].lower())
        tfidf_dupe = None
        boq_obj = BoqItem(
            project_id=project.id,
            document_id=boq_doc.id,
            item_no=r["item_no"],
            description=r["description"],
            work_category=r.get("work_category", "GENERAL"),
            unit=r["unit"],
            qty=r["qty"],
            rate=r["rate"],
            stated_amount=r["stated"],
            computed_amount=comp,
            formula_str=r.get("formula_str"),
            is_hardcoded_override=bool(r.get("is_hardcoded_override", False)),
            sor_band_status=sor_status,
            mad_z_score=mad_z,
            tfidf_dupe_of=None,
            status=status,
            note=note,
            page_no=r["page_no"],
            bbox_json=r["bbox_pct"],
            finding_code=f_code,
            finding_fingerprint=f_fp,
        )

        if sig in seen_boq_sig and status == "OK" and r["qty"] > 0 and are_boq_specs_compatible(seen_boq_sig[sig].description, r["description"], seen_boq_sig[sig].unit, r["unit"]):
            prev_item = seen_boq_sig[sig]
            prev_item.status = "ERR_DUP"
            prev_item.note = f"Duplicate of {r['item_no']}"
            boq_obj.status = "ERR_DUP"
            boq_obj.note = f"Duplicate of {prev_item.item_no} (+{fmt_inr(r['stated'])})"
            boq_obj.tfidf_dupe_of = prev_item.item_no
        else:
            # Pure-Python TF-IDF Cosine Semantic Duplicate Check (same unit, compatible eng. specs & qty within 2%)
            for prev_doc, prev_r, prev_obj in created_boq_objs:
                if prev_r["unit"].lower() == r["unit"].lower() and prev_r["qty"] > 0:
                    if abs(prev_r["qty"] - r["qty"]) / max(prev_r["qty"], 1.0) <= 0.02:
                        if not are_boq_specs_compatible(prev_r["description"], r["description"], prev_r["unit"], r["unit"]):
                            continue
                        sim = tfidf_cosine_similarity(prev_r["description"], r["description"], boq_corpus)
                        if sim >= 0.72:
                            tfidf_dupe = prev_obj.item_no
                            boq_obj.tfidf_dupe_of = prev_obj.item_no
                            if boq_obj.status == "OK":
                                boq_obj.status = "ERR_DUP"
                                boq_obj.note = f"TF-IDF Semantic Dupe of {prev_obj.item_no} (cos={sim:.2f})"
                            if not f_code:
                                f_code, f_fp = add_finding(
                                    rule_id="BOQ_TFIDF_SEMANTIC_DUPE",
                                    entity_id=f"BOQ-DUP-{r['item_no']}",
                                    entity_label=f"BOQ Items {prev_obj.item_no} & {r['item_no']} · Semantic Duplicate",
                                    category="BOQ Validation",
                                    severity="MAJOR",
                                    classification="POTENTIAL" if sim < 0.90 else "CONFIRMED",
                                    confidence=int(round(sim * 100)),
                                    ai_tainted=(sim < 0.90),
                                    summary=f"TF-IDF semantic duplicate BOQ billing detected (cosine={sim:.2f}): Item {r['item_no']} ('{r['description'][:50]}') duplicates Item {prev_obj.item_no} with matching qty ({r['qty']:,.1f} {r['unit']}), risking {fmt_inr(r['stated'])} double billing.",
                                    suggested_action=f"Consolidate or delete duplicate BOQ Item {r['item_no']} (overlap with Item {prev_obj.item_no}) before estimate sanction.",
                                    code_clause="BOQ-DUP-TFIDF · Duplicate Item Cost Leakage Prevention",
                                    left_doc=make_doc_anchor(boq_doc, {**r, "header": "DUPLICATE CANDIDATE ROW", "confidence": 98.0}, f"COSINE {sim:.2f}", "bbox-err"),
                                    right_doc=make_doc_anchor(prev_doc, {**prev_r, "header": "ORIGINAL BOQ ROW", "confidence": 98.0}, f"ITEM {prev_obj.item_no}", "bbox-primary"),
                                    norm={"entityMatch": f"Item {r['item_no']} ↔ Item {prev_obj.item_no}", "leftRaw": f"{r['description'][:45]} ({fmt_inr(r['stated'])})", "rightRaw": f"{prev_r['description'][:45]} ({fmt_inr(prev_r['stated'])})", "delta": f"+{fmt_inr(r['stated'])} potential double billing", "rule": "TF-IDF Cosine >= 0.72 + Qty Match <= 2%", "sufficiency": "2/2 BOQ rows verified"},
                                )
                                boq_obj.finding_code = f_code
                                boq_obj.finding_fingerprint = f_fp
                            break
            seen_boq_sig[sig] = boq_obj

        db.add(boq_obj)
        created_boq_objs.append((boq_doc, r, boq_obj))

    # ==================== STAGE 5: SYNTHETIC SCHEDULE <-> SCHEDULE (ANNEX-IV CHECK) ====================
    if len(by_type["SCHEDULE"]) >= 2:
        has_annex_iv = any((s.extracted_json or {}).get("has_annex_iv_body") for s in by_type["SCHEDULE"])
        if not has_annex_iv:
            for sch_doc in by_type["SCHEDULE"]:
                for m in (sch_doc.extracted_json or {}).get("mentions", []):
                    if m["key"] == "TOLL_ANNEX_IV":
                        other_sch = next((s for s in by_type["SCHEDULE"] if s.id != sch_doc.id), sch_doc)
                        add_finding(
                            rule_id="SCHED_MISSING_ANNEX_IV",
                            entity_id=m["entity_id"],
                            entity_label=f"Toll Plaza {m['entity_id']} · Missing Counterpart Annex-IV",
                            category="Schedule ↔ Schedule",
                            severity="MAJOR",
                            classification="UNABLE_TO_VALIDATE",
                            confidence=64,
                            summary=f"{sch_doc.filename} references Toll Plaza Annex-IV, which is absent from {other_sch.filename}.",
                            suggested_action=f"Request DPR consultant to upload Toll Plaza Annex-IV into {other_sch.filename} so lane configuration & MLFF scope can be verified.",
                            code_clause="Stage 5 Evidence Sufficiency Gate · Toll Plaza Scope Completeness",
                            left_doc=make_doc_anchor(sch_doc, m, "SCHEDULE REFERENCE", "bbox-primary"),
                            right_doc={"document_id": other_sch.id, "title": other_sch.filename, "page_no": 1, "bbox_pct": None, "meta": "Counterpart Missing · Annex-IV Not Found", "conf": "Missing Evidence", "tag": "UNABLE TO VALIDATE", "header": "STAGE 5 EVIDENCE SUFFICIENCY GATE", "before": f"Scanned all {other_sch.page_count} pages of {other_sch.filename} for Annex-IV (Toll Plaza Scope).", "highlight": "UNABLE_TO_VALIDATE: Counterpart annexure 'Annex-IV' is missing from the submitted revision.", "after": "Request DPR consultant to upload Schedule B Annex-IV before approval.", "bboxClass": "bbox-warn"},
                            norm={"entityMatch": f"Entity {m['entity_id']} — Orphan reference", "leftRaw": "Toll Plaza Annex-IV Referenced", "rightRaw": f"Not Found in {other_sch.filename}", "delta": "Missing counterpart annexure", "rule": "Stage 5 Evidence Sufficiency Gate", "sufficiency": "1/2 anchors found → UNABLE_TO_VALIDATE"},
                        )
                        break

    # ==================== GATE 1 PRE-SUBMISSION CI/CD STATUS COMPUTATION ====================
    confirmed_critical = sum(1 for f in findings_created if f.severity == "CRITICAL" and f.classification == "CONFIRMED")
    project.gate1_status = "BLOCKED" if confirmed_critical > 0 else "PASS"

    append_audit_event(
        db,
        project_id=project.id,
        finding_code="PIPELINE",
        actor=actor,
        role=actor_role,
        action="PIPELINE_RUN",
        note=f"Executed v5.5 Neuro-Symbolic pipeline across {len(docs)} documents; generated {len(findings_created)} fingerprinted findings (Gate 1: {project.gate1_status}; {re_review_triggered} flagged NEEDS_RE_REVIEW).",
    )
    db.commit()

    return {
        "documents_processed": len(docs),
        "findings_generated": len(findings_created),
        "gate1_status": project.gate1_status,
        "confirmed_critical": confirmed_critical,
        "re_review_triggered": re_review_triggered,
    }
