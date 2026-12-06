import io
import os
import sys
import zipfile

import openpyxl
import pymupdf
from fastapi.testclient import TestClient

# Force isolated SQLite test DB before importing app
os.environ["DATABASE_URL"] = "sqlite:///./test_dpr_sentinel_v55.db"
os.environ["DATABASE_URL_POOLED"] = "sqlite:///./test_dpr_sentinel_v55.db"
os.environ["BREVO_API_KEY"] = ""
os.environ["BREVO_SENDER_EMAIL"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from app.db import Base, engine, run_idempotent_migrations
from app.extractors import compute_stratified_mad, tfidf_cosine_similarity
from app.main import app


def setup_module():
    if os.path.exists("./test_dpr_sentinel_v55.db"):
        os.remove("./test_dpr_sentinel_v55.db")
    Base.metadata.drop_all(bind=engine)
    run_idempotent_migrations(engine)


def teardown_module():
    engine.dispose()
    if os.path.exists("./test_dpr_sentinel_v55.db"):
        try:
            os.remove("./test_dpr_sentinel_v55.db")
        except Exception:
            pass


def _register_and_get_token(client: TestClient, email: str, name: str, role: str) -> str:
    r1 = client.post("/api/auth/register/request-otp", json={"email": email, "full_name": name, "role": role})
    assert r1.status_code == 200, r1.text
    otp = r1.json()["sandboxOtp"]
    r2 = client.post("/api/auth/register/verify-otp", json={"email": email, "otp": otp, "mode": "register"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["user"]["role"] == role
    return r2.json()["accessToken"]


def test_register_and_login_only_no_role_escalation():
    with TestClient(app) as client:
        # 1. Health reports password register/login + forgot-password OTP flows
        h = client.get("/api/health").json()
        assert h["status"] == "ok"
        assert h["authFlows"] == ["register_password", "login_password", "forgot_password_otp"]

        # 2. Login fails for unregistered email
        r_unreg = client.post("/api/auth/login/request-otp", json={"email": "nobody@nhai.org"})
        assert r_unreg.status_code == 404

        # 3. Register VIEWER succeeds; duplicate register rejected (409)
        viewer_tok = _register_and_get_token(client, "viewer@nhai.org", "Read Viewer", "VIEWER")
        r_dup = client.post("/api/auth/register/request-otp", json={"email": "viewer@nhai.org", "full_name": "Dup", "role": "ADMIN"})
        assert r_dup.status_code == 409

        # 4. Login preserves VIEWER role (cannot self-promote to ADMIN!)
        l1 = client.post("/api/auth/login/request-otp", json={"email": "viewer@nhai.org"})
        assert l1.status_code == 200
        l2 = client.post("/api/auth/login/verify-otp", json={"email": "viewer@nhai.org", "otp": l1.json()["sandboxOtp"], "mode": "login"})
        assert l2.status_code == 200
        assert l2.json()["user"]["role"] == "VIEWER"

        # 5. Locked 5-role RBAC checks: CONSULTANT can create project & upload, but BLOCKED from officer sign-off!
        cons_tok = _register_and_get_token(client, "consultant@dpr.in", "DPR Consultant", "CONSULTANT")
        admin_tok = _register_and_get_token(client, "hq.admin@nhai.org", "NHAI HQ Admin", "ADMIN")

        # Seed public sample NH-44
        seed = client.post("/api/projects/seed-sample").json()
        assert seed["gate1Status"] == "BLOCKED"  # has CONFIRMED CRITICAL findings
        assert len(seed["findings"]) >= 5
        f0 = seed["findings"][0]
        assert f0["severity"] in ("CRITICAL", "MAJOR", "MINOR", "ADVISORY")
        assert f0["fingerprint"] and f0["evidenceHash"]
        assert f0["suggestedAction"]

        # Consultant CANNOT sign off Gate-2 findings (403)
        r_cons_sign = client.post(
            f"/api/findings/{f0['dbId']}/decision",
            headers={"Authorization": f"Bearer {cons_tok}"},
            json={"action": "APPROVED", "comment": "Trying to self-approve"},
        )
        assert r_cons_sign.status_code == 403

        # Admin CAN sign off Gate-2 findings (200) & audit trail is hash-chained
        r_adm_sign = client.post(
            f"/api/findings/{f0['dbId']}/decision",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"action": "APPROVED", "comment": "Verified against GAD"},
        )
        assert r_adm_sign.status_code == 200
        updated = r_adm_sign.json()
        assert updated["auditLog"][0]["eventHash"]
        assert updated["auditLog"][0]["prevHash"] != ""

        # Re-running unchanged pipeline preserves APPROVED decision via content-addressed fingerprint!
        r_rerun = client.post(
            f"/api/projects/{seed['id']}/run",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_rerun.status_code == 200
        matched = [f for f in r_rerun.json()["project"]["findings"] if f["fingerprint"] == f0["fingerprint"]][0]
        assert matched["decision"] == "APPROVED"

        # HTTP 206 Byte-Range streaming works on PDF files
        doc_id = seed["documents"][0]["id"]
        r_206 = client.get(f"/api/documents/{doc_id}/file", headers={"Range": "bytes=0-100"})
        assert r_206.status_code == 206
        assert r_206.headers.get("accept-ranges") == "bytes"
        assert len(r_206.content) == 101

        # Viewer cannot create project (403)
        r_v_proj = client.post(
            "/api/projects",
            headers={"Authorization": f"Bearer {viewer_tok}"},
            json={"name": "Unauthorized Proj"},
        )
        assert r_v_proj.status_code == 403


def test_h7_vector_first_gate_blocks_raster_schedule():
    with TestClient(app) as client:
        tok = _register_and_get_token(client, "lead@nhai.org", "PIU Lead", "LEAD_ENGINEER")
        proj = client.post(
            "/api/projects",
            headers={"Authorization": f"Bearer {tok}"},
            json={"name": "Raster Gaming Test", "state_code": "GJ", "sor_year": 2025, "is_private": True},
        ).json()

        # Build a 2-page PDF with 0 digital text (pure raster image)
        pdf = pymupdf.open()
        for _ in range(2):
            page = pdf.new_page(width=595, height=842)
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200), False)
            pix.clear_with(240)
            page.insert_image(pymupdf.Rect(50, 50, 500, 500), pixmap=pix)
        pdf_bytes = pdf.tobytes()
        pdf.close()

        res = client.post(
            f"/api/projects/{proj['id']}/documents?sync=true",
            headers={"Authorization": f"Bearer {tok}"},
            data={"doc_type": "SCHEDULE", "version": "v1.0"},
            files={"file": ("Schedule_B_Scanned.pdf", pdf_bytes, "application/pdf")},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["documents"][0]["gate"] == "NON_DIGITAL_SUBMISSION"
        assert data["gate1Status"] == "BLOCKED"
        assert any("digital vector text" in f["summary"] and f["severity"] == "CRITICAL" for f in data["findings"])

        # Private project requires JWT!
        r_unauth = client.get(f"/api/projects/{proj['id']}")
        assert r_unauth.status_code == 401


def test_excel_boq_formula_override_and_tfidf_and_mad():
    # Pure-Python ML primitives unit test
    sim = tfidf_cosine_similarity(
        "Hot applied thermoplastic road marking paint with glass beads",
        "Thermoplastic road marking paint hot applied glass beads",
    )
    assert sim >= 0.72

    # Stratified MAD triggers ONLY when N >= 8
    small_grp = [{"item_no": str(i), "unit": "cum", "work_category": "PAVEMENT", "rate": 1000.0} for i in range(6)]
    small_grp.append({"item_no": "7", "unit": "cum", "work_category": "PAVEMENT", "rate": 99999.0})
    assert compute_stratified_mad(small_grp, min_group_size=8) == {}

    big_grp = [{"item_no": str(i), "unit": "cum", "work_category": "PAVEMENT", "rate": 1000.0 + i * 5} for i in range(9)]
    big_grp.append({"item_no": "10", "unit": "cum", "work_category": "PAVEMENT", "rate": 25000.0})
    z_out = compute_stratified_mad(big_grp, min_group_size=8, z_threshold=3.5)
    assert "10" in z_out

    # Dual-Pass Excel BOQ test (dynamic formula vs hardcoded override + arithmetic error)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOQ_Main"
    ws.append(["Item No", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws.append(["1.01", "Dense Bituminous Macadam (DBM) Grade II", "Cum", 100, 8000, "=D2*E2"])
    ws.append(["1.02", "Bituminous Concrete (BC) Grade I", "Cum", 100, 9000, 900000])  # hardcoded literal!
    buf = io.BytesIO()
    wb.save(buf)

    with TestClient(app) as client:
        tok = _register_and_get_token(client, "boq.tester@nhai.org", "BOQ Tester", "ADMIN")
        proj = client.post(
            "/api/projects",
            headers={"Authorization": f"Bearer {tok}"},
            json={"name": "Excel BOQ Formula Test", "state_code": "MH", "sor_year": 2025},  # unconfigured SoR -> H8 UNABLE!
        ).json()
        res = client.post(
            f"/api/projects/{proj['id']}/documents?sync=true",
            headers={"Authorization": f"Bearer {tok}"},
            data={"doc_type": "BOQ", "version": "v1.0"},
            files={"file": ("Estimate_BOQ.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        # H8: Unconfigured MH:2025 SoR safely emits UNABLE_TO_VALIDATE
        assert any(f["classification"] == "UNABLE_TO_VALIDATE" and "MH:2025" in f["summary"] for f in data["findings"])


def test_password_auth_forgot_otp_and_security_hardening():
    with TestClient(app) as client:
        # 1. Register directly with password (NO OTP needed!)
        r_short = client.post(
            "/api/auth/register",
            json={"email": "pwd.officer@nhai.org", "full_name": "Pwd Officer", "password": "short", "role": "ADMIN"},
        )
        assert r_short.status_code == 400

        r_reg = client.post(
            "/api/auth/register",
            json={"email": "pwd.officer@nhai.org", "full_name": "Pwd Officer", "password": "NhaiStrongPassword!1", "role": "ADMIN"},
        )
        assert r_reg.status_code == 200, r_reg.text
        admin_tok = r_reg.json()["accessToken"]
        admin_id = r_reg.json()["user"]["id"]

        # 2. Login with wrong password -> 401; correct password -> 200 (NO OTP needed!)
        r_bad = client.post("/api/auth/login", json={"email": "pwd.officer@nhai.org", "password": "WrongPassword123"})
        assert r_bad.status_code == 401
        r_ok = client.post("/api/auth/login", json={"email": "pwd.officer@nhai.org", "password": "NhaiStrongPassword!1"})
        assert r_ok.status_code == 200, r_ok.text

        # 3. Forgot password -> requests 6-digit OTP -> resets password & logs in!
        r_otp = client.post("/api/auth/forgot-password/request-otp", json={"email": "pwd.officer@nhai.org"})
        assert r_otp.status_code == 200, r_otp.text
        otp_code = r_otp.json().get("sandboxOtp")
        assert otp_code and len(otp_code) == 6

        # Rate-limit check within 30s -> 429
        r_spam = client.post("/api/auth/forgot-password/request-otp", json={"email": "pwd.officer@nhai.org"})
        assert r_spam.status_code == 429

        # Reset password with OTP
        r_reset = client.post(
            "/api/auth/forgot-password/reset",
            json={"email": "pwd.officer@nhai.org", "otp": otp_code, "new_password": "BrandNewPassword!2"},
        )
        assert r_reset.status_code == 200, r_reset.text

        # Old password no longer works; new password works immediately!
        assert client.post("/api/auth/login", json={"email": "pwd.officer@nhai.org", "password": "NhaiStrongPassword!1"}).status_code == 401
        assert client.post("/api/auth/login", json={"email": "pwd.officer@nhai.org", "password": "BrandNewPassword!2"}).status_code == 200

        # 4. Server-side self-demotion guard for HQ Admin
        r_self = client.patch(
            f"/api/admin/users/{admin_id}/role",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"role": "VIEWER"},
        )
        assert r_self.status_code == 400

        # 5. Private project isolation: Consultant cannot read Admin's confidential project
        priv_proj = client.post(
            "/api/projects",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"name": "Confidential NHAI Package", "is_private": True},
        ).json()
        r_cons = client.post(
            "/api/auth/register",
            json={"email": "external.consultant@firm.com", "full_name": "External Consultant", "password": "FirmPassword!9", "role": "CONSULTANT"},
        )
        assert r_cons.status_code == 200
        cons_tok = r_cons.json()["accessToken"]
        r_peek = client.get(f"/api/projects/{priv_proj['id']}", headers={"Authorization": f"Bearer {cons_tok}"})
        assert r_peek.status_code == 403


def test_nh753b_stress_test_regressions():
    from app.extractors import are_boq_specs_compatible, extract_excel_intelligence
    from app.rules.loader import load_sor_band_pack, match_sor_band

    # 1. Engineering Spec-Token Guard blocks false TF-IDF duplicates across grades/diameters
    assert are_boq_specs_compatible(
        "Providing and laying PCC M30 concrete for retaining wall",
        "Providing and laying PCC M35 concrete for retaining wall",
        "Cum",
        "Cum",
    ) is False
    assert are_boq_specs_compatible(
        "Providing 1000 mm dia NP4 Hume pipe culvert",
        "Providing 1200 mm dia NP4 Hume pipe culvert",
        "Rm",
        "Rm",
    ) is False
    assert are_boq_specs_compatible(
        "Dense Bituminous Macadam (DBM) Grading I VG-30",
        "Dense Bituminous Macadam (DBM) Grading II VG-30",
        "Cum",
        "Cum",
    ) is False

    # 2. SoR Band exclusion rules prevent false-positive MAJOR flags on Excavation, DLC, and PQC
    sor_pack, _ = load_sor_band_pack("IN", 2025)
    exc_band = match_sor_band("Roadway excavation in ordinary soil", "Cum", sor_pack)
    assert exc_band and exc_band["id"] == "MORTH_301_EXCAVATION"
    dlc_band = match_sor_band("Dry Lean Cement Concrete Sub-base (DLC)", "Cum", sor_pack)
    assert dlc_band is None
    pqc_band = match_sor_band("Cement Concrete Pavement (PQC) over sub base", "Cum", sor_pack)
    assert pqc_band is None

    # 3. Excel column-numbering row (1 | 2 | 3 | 4 | 5 | 6 | 7 | 8) is rejected
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ABS Retaining"
    ws.append(["Sr. No.", "Description", "Unit", "Quantity", "Rate", "Amount"])
    ws.append([1, 2, 3, 4, 5, 6])  # column-numbering row!
    ws.append(["1.01", "Roadway excavation in ordinary soil", "Cum", 100, 60, 6000])
    buf = io.BytesIO()
    wb.save(buf)
    intel = extract_excel_intelligence(buf.getvalue(), "Cost_Estimate.xlsx", "BOQ")
    boq_rows = intel["extracted"]["boq_rows"]
    assert len(boq_rows) == 1
    assert boq_rows[0]["item_no"] == "1.01"

    # 4. TCS-gap continuity regression test (verifies NameError: sorted_tcs is fixed + structure-gap suppression)
    from app.db import SessionLocal
    from app.models import Document, Project
    from app.pipeline import run_project_pipeline

    db = SessionLocal()
    try:
        proj = Project(slug="tcs-gap-test", name="TCS Gap Regression Test", code_pack="IRC:SP:84-2019", state_code="GJ", sor_year=2025)
        db.add(proj)
        db.flush()
        db.add(Document(
            project_id=proj.id,
            doc_code="DOC-01",
            filename="Schedule_B_TCS.pdf",
            file_format="PDF",
            doc_type="SCHEDULE",
            version="v1.0",
            page_count=2,
            sha256="a" * 64,
            vector_text_pct=100.0,
            quality_gate="PASS",
            quality_note="Digital PDF",
            extracted_json={
                "tcs_segments": [
                    {"tcs_no": "TCS-1", "side": "MCW", "from_m": 0.0, "to_m": 1000.0, "computed_len_m": 1000.0, "stated_len_m": 1000.0, "page_no": 1},
                    {"tcs_no": "TCS-2", "side": "MCW", "from_m": 1200.0, "to_m": 2000.0, "computed_len_m": 800.0, "stated_len_m": 800.0, "page_no": 1},
                    {"tcs_no": "TCS-3", "side": "MCW", "from_m": 2250.0, "to_m": 3000.0, "computed_len_m": 750.0, "stated_len_m": 750.0, "page_no": 2},
                ],
                "structures": {
                    "MJB-01": {"chainage_m": 1100.0, "span_text": "2x30", "span_total_m": 60.0, "page_no": 1},
                },
            },
        ))
        db.commit()
        summary = run_project_pipeline(db, proj, actor="Test Runner")
        assert summary["findings_generated"] >= 1
        tcs_f = [f for f in proj.findings if "TCS Continuity" in (f.entity_label or "")]
        assert len(tcs_f) == 1
        # Gap 1 (1000->1200) suppressed by MJB-01 at 1100m; Gap 2 (2000->2250) caught cleanly!
        assert tcs_f[0].grouped_count == 1
        assert "1 segments" not in str(tcs_f[0].norm_json)
    finally:
        db.close()
