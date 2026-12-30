import hashlib
import hmac
import logging
import os
import re
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import quote

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _cfg() -> dict:
    """Lazy env read (never at import) so missing vars can't crash the app."""
    return {
        "enabled": os.environ.get("EMAIL_ENABLED", "").lower() == "true",
        "host": os.environ.get("SMTP_HOST", ""),
        "port": int(os.environ.get("SMTP_PORT", "587") or "587"),
        "username": os.environ.get("SMTP_USERNAME", ""),
        "password": os.environ.get("SMTP_PASSWORD", ""),
        # SES (587) uses STARTTLS; local dev SMTP (Mailpit :1025) is plain.
        "use_tls": os.environ.get("SMTP_USE_TLS", "true").lower() == "true",
        "from_addr": os.environ.get("EMAIL_FROM", ""),
        "from_name": os.environ.get("EMAIL_FROM_NAME", ""),
    }


def normalize_recipients(addresses, max_recipients: int = 20) -> list[str]:
    """Trim/lowercase/dedupe/validate; invalid entries are dropped."""
    if isinstance(addresses, str):
        addresses = [addresses]
    out: list[str] = []
    seen = set()
    for raw in addresses or []:
        addr = str(raw).strip().lower()
        if not addr or addr in seen or not _EMAIL_RE.match(addr):
            continue
        seen.add(addr)
        out.append(addr)
        if len(out) >= max_recipients:
            break
    return out


def send_email(to, subject: str, body: str, html_body: str | None = None) -> bool:
    """Send an email (plain text, plus HTML alternative if given). Returns True on success.

    Never raises: disabled/misconfigured/failed sends log and return False,
    so mail can never break a payment flow. Works against any SMTP server
    via env vars — local dev SMTP today, AWS SES SMTP in prod.
    """
    cfg = _cfg()
    if not cfg["enabled"]:
        logging.info("email disabled (EMAIL_ENABLED != true); skipping send to %s", to)
        return False
    if not cfg["host"] or not cfg["from_addr"]:
        logging.error("email misconfigured: SMTP_HOST / EMAIL_FROM unset; skipping send to %s", to)
        return False

    recipients = normalize_recipients(to)
    if not recipients:
        logging.warning("email send skipped: no valid recipients in %r", to)
        return False

    msg = EmailMessage()
    msg["From"] = (
        formataddr((cfg["from_name"], cfg["from_addr"])) if cfg["from_name"] else cfg["from_addr"]
    )
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as smtp:
            if cfg["use_tls"]:
                smtp.starttls()
            if cfg["username"]:
                smtp.login(cfg["username"], cfg["password"])
            smtp.send_message(msg)
    except Exception:
        logging.exception("email send failed to %s via %s:%s", recipients, cfg["host"], cfg["port"])
        return False

    logging.info("email sent to %s subject=%r", recipients, subject)
    return True


# --------------------------------------------------------------- recipients

PLACEHOLDER_EMAIL = "no-email@kuryente.app"


def payer_name_email(payment) -> tuple[str, str]:
    """(name, email) from a payment record's PaymentBy (dict or legacy string)."""
    pb = (payment or {}).get("PaymentBy")
    if isinstance(pb, dict):
        email = pb.get("email") or ""
        return (pb.get("name") or email, email)
    if isinstance(pb, str) and pb:
        return (pb, pb if "@" in pb else "")
    return ("", "")


def is_unusable_email(email) -> bool:
    return not email or email == PLACEHOLDER_EMAIL or not _EMAIL_RE.match(email or "")


def admin_recipient() -> str:
    return os.environ.get("ADMIN_NOTIFICATION_EMAIL") or os.environ.get("AUTOMATE_EMAIL") or ""


# --------------------------------------------------------------- unsubscribe

def _unsubscribe_secret() -> str:
    return os.environ.get("EMAIL_UNSUBSCRIBE_SECRET", "") or ""


def make_unsubscribe_token(email: str) -> str:
    """HMAC-SHA256(secret, normalized_email) hex; '' when secret is unset."""
    secret = _unsubscribe_secret()
    if not secret:
        return ""
    norm = (email or "").strip().lower()
    return hmac.new(secret.encode(), norm.encode(), hashlib.sha256).hexdigest()


def verify_unsubscribe_token(email: str, token: str) -> bool:
    expected = make_unsubscribe_token(email)
    return bool(expected and token and hmac.compare_digest(expected, token.strip().lower()))


def unsubscribe_url_for(email: str, base_url: str) -> str | None:
    """Signed unsubscribe URL for a recipient, or None if unusable/secret unset."""
    if is_unusable_email(email):
        return None
    token = make_unsubscribe_token(email)
    if not token:
        logging.warning("unsubscribe URL skipped: EMAIL_UNSUBSCRIBE_SECRET unset")
        return None
    norm = email.strip().lower()
    return f"{(base_url or '').rstrip('/')}/unsubscribe?email={quote(norm, safe='')}&token={token}"


def is_opted_out(email: str) -> bool:
    """Fail-open: on any store error, log and return False (mail still sends)."""
    norm = (email or "").strip().lower()
    if not norm:
        return False
    try:
        from deps.cosmosdb import get_item_by_id
        return get_item_by_id("EmailOptOuts", norm) is not None
    except Exception:
        logging.warning("opt-out check failed for %s; sending anyway", norm, exc_info=True)
        return False


def record_opt_out(email: str) -> bool:
    norm = (email or "").strip().lower()
    if is_unusable_email(norm):
        return False
    try:
        from deps.cosmosdb import add_to_app
        add_to_app("EmailOptOuts", {
            "id": norm,
            "PartitionKey": "default",
            "Email": norm,
            "UnsubscribedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        return True
    except Exception:
        logging.exception("failed to record opt-out for %s", norm)
        return False


# --------------------------------------------------------------- dispatch

def _dispatch(email: str, build) -> bool:
    try:
        subject, text_body, html_body = build()
    except Exception:
        logging.exception("email template build failed for %s", email)
        return False
    return send_email(email, subject, text_body, html_body)


def notify_email(email, build) -> bool:
    """Send builder result to one explicit user recipient (e.g. manual-payment
    notify list). Skips unusable/opted-out addresses; never raises."""
    if is_unusable_email(email):
        logging.info("user email skipped: unusable recipient %r", email)
        return False
    if is_opted_out(email):
        logging.info("user email skipped: recipient opted out (%s)", email)
        return False
    return _dispatch(email, build)


def notify_payer(payment, build) -> bool:
    """Send builder result to the payment's payer. Skips placeholder/missing emails;
    a builder failure is logged, never raised."""
    _name, email = payer_name_email(payment)
    return notify_email(email, build)


def reminder_stage(now, threshold, sent) -> str | None:
    """Pure User 8 stage decision: '3d', '1d', or None.

    Sends the most urgent applicable stage only (never both). `sent` maps
    stage -> threshold ISO string already notified for; matching entry -> None.
    """
    from datetime import timedelta
    if threshold is None or threshold <= now:
        return None
    delta = threshold - now
    if delta <= timedelta(days=1):
        stage = "1d"
    elif delta <= timedelta(days=3):
        stage = "3d"
    else:
        return None
    threshold_iso = threshold.strftime("%Y-%m-%dT%H:%M:%SZ")
    if (sent or {}).get(stage) == threshold_iso:
        return None
    return stage


def notify_admin(build) -> bool:
    """Send builder result to the admin recipient. Skips when unconfigured/invalid."""
    email = admin_recipient()
    if not normalize_recipients(email):
        logging.info("admin email skipped: ADMIN_NOTIFICATION_EMAIL/AUTOMATE_EMAIL unset or invalid")
        return False
    return _dispatch(email, build)
