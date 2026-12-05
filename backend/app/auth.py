import hashlib
import hmac
import html as html_lib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Optional, Set

import httpx
import jwt
from fastapi import Depends, HTTPException, Header
from sqlalchemy.orm import Session

from .db import get_db
from .models import User

JWT_SECRET = os.getenv("JWT_SECRET") or "dpr-sentinel-v5-dev-secret-change-in-render"
JWT_ALGO = "HS256"
JWT_EXPIRY_HOURS = 24

VALID_ROLES: Set[str] = {"ADMIN", "LEAD_ENGINEER", "REVIEWER", "CONSULTANT", "VIEWER"}

ROLE_LABELS: Dict[str, str] = {
    "ADMIN": "Admin (NHAI HQ)",
    "LEAD_ENGINEER": "Lead Engineer (NHAI PIU)",
    "REVIEWER": "DPR Reviewer (Technical)",
    "CONSULTANT": "Consultant (Gate-1 Linter)",
    "VIEWER": "Viewer (Read-Only)",
}

ROLE_PERMISSIONS: Dict[str, Dict[str, bool]] = {
    "ADMIN": {
        "can_create_project": True,
        "can_delete_project": True,
        "can_upload_pdf": True,
        "can_run_pipeline": True,
        "can_decide_finding": True,
        "can_export_report": True,
        "can_email_report": True,
        "can_manage_users": True,
    },
    "LEAD_ENGINEER": {
        "can_create_project": True,
        "can_delete_project": False,
        "can_upload_pdf": True,
        "can_run_pipeline": True,
        "can_decide_finding": True,
        "can_export_report": True,
        "can_email_report": True,
        "can_manage_users": False,
    },
    "REVIEWER": {
        "can_create_project": False,
        "can_delete_project": False,
        "can_upload_pdf": True,
        "can_run_pipeline": True,
        "can_decide_finding": True,
        "can_export_report": True,
        "can_email_report": False,
        "can_manage_users": False,
    },
    "CONSULTANT": {
        "can_create_project": True,
        "can_delete_project": False,
        "can_upload_pdf": True,
        "can_run_pipeline": True,
        "can_decide_finding": False,  # Strictly blocked from NHAI Officer Sign-Off (Gate-2)
        "can_export_report": True,
        "can_email_report": False,
        "can_manage_users": False,
    },
    "VIEWER": {
        "can_create_project": False,
        "can_delete_project": False,
        "can_upload_pdf": False,
        "can_run_pipeline": False,
        "can_decide_finding": False,
        "can_export_report": True,
        "can_email_report": False,
        "can_manage_users": False,
    },
}


PBKDF2_ITERS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERS).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERS}${salt}${dk}"


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    if not stored_hash or not password:
        return False
    try:
        scheme, iters_str, salt, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_str)).hex()
        return hmac.compare_digest(dk, expected_hex)
    except Exception:
        return False


def generate_otp() -> str:
    return f"{secrets.randbelow(1000000):06d}"


def hash_otp(email: str, otp: str) -> str:
    payload = f"{email.strip().lower()}::{otp.strip()}::{JWT_SECRET}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "name": user.full_name,
        "role": user.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=JWT_EXPIRY_HOURS)).timestamp()),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)


def serialize_user(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "fullName": user.full_name,
        "role": user.role,
        "roleLabel": ROLE_LABELS.get(user.role, user.role),
        "permissions": ROLE_PERMISSIONS.get(user.role, ROLE_PERMISSIONS["VIEWER"]),
        "lastLoginAt": user.last_login_at.strftime("%Y-%m-%d %H:%M UTC") if user.last_login_at else "",
    }


def format_actor(user: User) -> str:
    return f"{user.full_name} · {ROLE_LABELS.get(user.role, user.role)} ({user.email})"


def get_optional_user(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> Optional[User]:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    try:
        decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
        user_id = int(decoded["sub"])
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired session token. Please log in again.")
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="User account no longer exists.")
    return user


def require_roles(allowed_roles: Set[str]) -> Callable:
    def _dependency(user: Optional[User] = Depends(get_optional_user)) -> User:
        if user is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required. Log in or register via Email OTP to perform this action.",
            )
        if user.role not in allowed_roles:
            allowed_str = ", ".join(sorted(allowed_roles))
            raise HTTPException(
                status_code=403,
                detail=f"RBAC Forbidden: Your role ({ROLE_LABELS.get(user.role, user.role)}) cannot perform this action. Allowed: {allowed_str}.",
            )
        return user

    return _dependency


# ==================== BREVO (SENDINBLUE) TRANSACTIONAL EMAIL ====================
async def send_brevo_email(
    to_email: str,
    to_name: str,
    subject: str,
    html_content: str,
) -> Dict[str, object]:
    api_key = (os.getenv("BREVO_API_KEY") or "").strip()
    sender_email = (os.getenv("BREVO_SENDER_EMAIL") or "").strip()
    sender_name = (os.getenv("BREVO_SENDER_NAME") or "DPR Sentinel v5.5").strip()

    if not api_key or not sender_email:
        return {
            "sent": False,
            "provider": "brevo_unconfigured",
            "reason": "BREVO_API_KEY or BREVO_SENDER_EMAIL is not configured in backend environment.",
        }

    body = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": to_email, "name": to_name or to_email.split("@")[0]}],
        "subject": subject,
        "htmlContent": html_content,
    }
    headers = {
        "api-key": api_key,
        "accept": "application/json",
        "content-type": "application/json",
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post("https://api.brevo.com/v3/smtp/email", json=body, headers=headers)
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"Brevo email delivery failed (HTTP {resp.status_code}): {resp.text[:220]}",
            )
        data = resp.json() if resp.content else {}
        return {"sent": True, "provider": "brevo", "messageId": data.get("messageId")}


def build_otp_email_html(otp: str, role: str, recipient_name: str, mode: str = "reset") -> str:
    role_label = html_lib.escape(ROLE_LABELS.get(role, role))
    safe_name = html_lib.escape(recipient_name or "Officer")
    safe_otp = html_lib.escape(otp)
    if mode == "reset":
        action_title = "Reset Your Password"
        action_line = f"Hello {safe_name}, we received a request to reset the password for your DPR Sentinel v5.5 account (<strong>{role_label}</strong>). Enter the 6-digit OTP below to set a new password."
    elif mode == "register":
        action_title = "Complete Your Registration"
        action_line = f"Hello {safe_name}, use the 6-digit code below to register your DPR Sentinel v5.5 account as <strong>{role_label}</strong>."
    else:
        action_title = "Your One-Time Login Code"
        action_line = f"Hello {safe_name}, use the 6-digit code below to log in to DPR Sentinel v5.5 ({role_label})."
    return f"""
    <div style="font-family:Inter,-apple-system,Segoe UI,Roboto,sans-serif;max-width:480px;margin:0 auto;padding:28px;background:#fafafa;color:#09090b;border:1px solid #e4e4e7;border-radius:12px;">
      <div style="font-size:12px;font-weight:600;letter-spacing:0.06em;text-transform:uppercase;color:#2563eb;margin-bottom:8px;">DPR Sentinel v5.5 · NHAI Verification</div>
      <h2 style="margin:0 0 10px;font-size:20px;font-weight:700;color:#09090b;">{action_title}</h2>
      <p style="margin:0 0 18px;font-size:13.5px;line-height:1.6;color:#3f3f46;">{action_line} This code expires in <strong>10 minutes</strong>.</p>
      <div style="background:#ffffff;border:1px solid #d4d4d8;border-radius:10px;padding:18px;text-align:center;font-family:JetBrains Mono,monospace;font-size:32px;font-weight:700;letter-spacing:0.28em;color:#09090b;">
        {safe_otp}
      </div>
      <p style="margin:18px 0 0;font-size:12px;color:#71717a;line-height:1.5;">
        If you did not request this code, you can safely ignore this email. Your existing password remains unchanged.
      </p>
    </div>
    """


def build_audit_summary_email_html(project_name: str, code_pack: str, findings: list, sender_actor: str, gate1_status: str = "PENDING") -> str:
    crit = sum(1 for f in findings if f.get("severity") == "CRITICAL")
    maj = sum(1 for f in findings if f.get("severity") == "MAJOR")
    minr = sum(1 for f in findings if f.get("severity") == "MINOR")
    adv = sum(1 for f in findings if f.get("severity") == "ADVISORY")
    rows_html = "".join(
        f"""<tr>
            <td style="padding:8px;border-bottom:1px solid #e4e4e7;font-family:monospace;font-weight:600;">{html_lib.escape(str(f['id']))}</td>
            <td style="padding:8px;border-bottom:1px solid #e4e4e7;font-weight:600;">{html_lib.escape(str(f.get('severity','MAJOR')))}</td>
            <td style="padding:8px;border-bottom:1px solid #e4e4e7;">{html_lib.escape(str(f['classification']))}</td>
            <td style="padding:8px;border-bottom:1px solid #e4e4e7;">{html_lib.escape(str(f['decision']))}</td>
            <td style="padding:8px;border-bottom:1px solid #e4e4e7;">{html_lib.escape(str(f['summary']))}<br/><span style="color:#2563eb;font-size:11px;">Action: {html_lib.escape(str(f.get('suggestedAction','')))}</span></td>
        </tr>"""
        for f in findings
    )
    return f"""
    <div style="font-family:Inter,-apple-system,Segoe UI,Roboto,sans-serif;max-width:720px;margin:0 auto;padding:24px;background:#ffffff;color:#09090b;border:1px solid #e4e4e7;border-radius:12px;">
      <div style="font-size:11px;font-weight:600;letter-spacing:0.06em;text-transform:uppercase;color:#2563eb;">DPR Sentinel v5.5 · Official NHAI Verification Brief · Machine-Generated For Officer Review</div>
      <h2 style="margin:6px 0 4px;font-size:18px;">{html_lib.escape(str(project_name))}</h2>
      <p style="margin:0 0 14px;font-size:12.5px;color:#71717a;">Standards: {html_lib.escape(str(code_pack))} · Gate-1 Status: <strong>{html_lib.escape(str(gate1_status))}</strong> · Sent by {html_lib.escape(str(sender_actor))}</p>
      <div style="display:flex;gap:10px;margin-bottom:16px;font-size:12px;">
        <span style="padding:5px 10px;border-radius:6px;background:#fef2f2;color:#dc2626;font-weight:600;">Critical: {crit}</span>
        <span style="padding:5px 10px;border-radius:6px;background:#fffbeb;color:#d97706;font-weight:600;">Major: {maj}</span>
        <span style="padding:5px 10px;border-radius:6px;background:#eff6ff;color:#2563eb;font-weight:600;">Minor: {minr}</span>
        <span style="padding:5px 10px;border-radius:6px;background:#f4f4f5;color:#52525b;font-weight:600;">Advisory: {adv}</span>
      </div>
      <table style="width:100%;border-collapse:collapse;font-size:12px;text-align:left;">
        <thead>
          <tr style="background:#f4f4f5;color:#52525b;">
            <th style="padding:8px;">ID</th><th style="padding:8px;">Severity</th><th style="padding:8px;">Gate</th><th style="padding:8px;">Decision</th><th style="padding:8px;">Observation &amp; Suggested Action</th>
          </tr>
        </thead>
        <tbody>{rows_html}</tbody>
      </table>
      <p style="margin:16px 0 0;font-size:11.5px;color:#71717a;">Notice: Pending Field &amp; Geotechnical Appraisal. Inspect live evidence at https://ayushdixit1-av.github.io/dpr-sentinel-v5/</p>
    </div>
    """
