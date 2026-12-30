"""Email template builders: return (subject, text_body, html_body).

Designs follow the approved samples in ../../email-templates/.
HTML uses inline styles + tables (email-client safe). User templates
include an unsubscribe button only when `unsubscribe_url` is given;
the waiver itself lives on the confirmation page reached after clicking
(see PLAN.md §3.1) and is never part of the email.
"""

import html
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_MANILA = ZoneInfo("Asia/Manila")
_UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


# ---------------------------------------------------------------- helpers

def format_manila(value) -> str:
    """UTC datetime or '%Y-%m-%dT%H:%M:%SZ' string -> 'Jan 15, 2026, 2:00 PM' (Asia/Manila)."""
    if value is None:
        return ""
    try:
        if isinstance(value, str):
            dt = datetime.strptime(value, _UTC_FMT).replace(tzinfo=timezone.utc)
        elif isinstance(value, datetime):
            dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        else:
            return str(value)
    except (ValueError, TypeError):
        return str(value)
    return dt.astimezone(_MANILA).strftime("%b %d, %Y, %-I:%M %p")


def format_peso(amount) -> str:
    try:
        return f"₱{float(amount):,.2f}"
    except (TypeError, ValueError):
        return ""


def _rows(pairs):
    return [(k, v) for k, v in pairs if v not in (None, "")]


def _render(*, subject, header_bg, header_sub, pill_text, pill_bg, pill_color,
            heading, intro, rows, cta_label, cta_url, unsubscribe_url=None,
            reason=None, footer_note=None):
    rows = _rows(rows)
    esc = lambda s: html.escape(str(s), quote=True)

    text_lines = [heading, "", intro, ""]
    if reason:
        text_lines += [f"Reason: {reason}", ""]
    text_lines += [f"{k}: {v}" for k, v in rows]
    text_lines += ["", f"{cta_label}: {cta_url}"]
    if unsubscribe_url:
        text_lines += ["", f"Unsubscribe from email notifications: {unsubscribe_url}"]
    text_lines += ["", "This is an automated message from Kuryente App. Please do not reply to this email."]
    if footer_note:
        text_lines += [footer_note]
    text_body = "\n".join(text_lines) + "\n"

    trs = "".join(
        '<tr><td style="padding:10px 0;border-bottom:1px solid #E2E8F0;font-size:14px;color:#64748B">'
        f'{esc(k)}</td><td style="padding:10px 0;border-bottom:1px solid #E2E8F0;font-size:14px;'
        f'color:#0F172A;font-weight:600;text-align:right">{esc(v)}</td></tr>'
        for k, v in rows
    )
    reason_html = (
        '<div style="background:#FEF2F2;border:1px solid #FECACA;border-radius:8px;padding:14px 16px;'
        f'font-size:14px;color:#991B1B;margin:16px 0"><strong>Reason:</strong> {esc(reason)}</div>'
        if reason else ""
    )
    unsub_html = (
        '<div style="margin-top:14px;border-top:1px solid #E2E8F0;padding-top:14px">'
        f'<a href="{esc(unsubscribe_url)}" style="display:inline-block;border:1px solid #CBD5E1;'
        'color:#475569;text-decoration:none;font-size:12px;font-weight:600;padding:6px 12px;'
        'border-radius:6px">Unsubscribe from email notifications</a></div>'
        if unsubscribe_url else ""
    )
    cta_bg = header_bg if header_bg != "#0F172A" else "#4338CA"
    html_body = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F8FAFC;margin:0">
<tr><td align="center" style="padding:16px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border:1px solid #E2E8F0;border-radius:12px;overflow:hidden;font-family:Inter,Helvetica,Arial,sans-serif">
<tr><td style="background:{header_bg};color:#ffffff;padding:22px 28px">
<div style="font-weight:700;font-size:18px">Kuryente App</div>
<div style="font-size:13px;opacity:.85">{esc(header_sub)}</div></td></tr>
<tr><td style="padding:28px;color:#334155;font-size:14px;line-height:1.6">
<span style="display:inline-block;background:{pill_bg};color:{pill_color};font-weight:600;font-size:12px;padding:4px 10px;border-radius:999px">{esc(pill_text)}</span>
<div style="color:#0F172A;font-size:20px;font-weight:700;margin:12px 0 8px">{esc(heading)}</div>
<p style="margin:0 0 8px">{esc(intro)}</p>
{reason_html}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin:16px 0">{trs}</table>
<a href="{esc(cta_url)}" style="display:inline-block;background:{cta_bg};color:#ffffff;text-decoration:none;font-weight:600;padding:12px 22px;border-radius:8px;font-size:14px">{esc(cta_label)}</a>
</td></tr>
<tr><td style="padding:18px 28px;font-size:12px;color:#94A3B8;border-top:1px solid #E2E8F0;line-height:1.6">
This is an automated message from Kuryente App. Please do not reply to this email.<br>Questions about your bill? Open the support chat in the app.
{unsub_html}</td></tr>
</table></td></tr></table>"""
    return subject, text_body, html_body


# ---------------------------------------------------------------- user templates

def payment_pending_user(*, payer_name, amount, method, reference=None,
                         estimated_days=None, submitted_at=None, view_url,
                         unsubscribe_url=None):
    """User 1 — payment received, pending review."""
    return _render(
        subject="[Kuryente] Payment received — under review",
        header_bg="#4338CA", header_sub="Elec / water payment updates",
        pill_text="PENDING REVIEW", pill_bg="#FEF3C7", pill_color="#92400E",
        heading=f"Payment received, {payer_name}",
        intro=("We received your payment and it is now under review. You will get another "
               "email once it is approved or if we need a clearer screenshot. While your "
               "payment is being checked, your current timer remains active."),
        rows=[("Amount", format_peso(amount)), ("Method", method),
              ("Reference no.", reference),
              ("Estimated coverage", f"{estimated_days} days" if estimated_days is not None else None),
              ("Submitted", format_manila(submitted_at) or None),
              ("Status", "Pending review")],
        cta_label="View my payments", cta_url=view_url,
        unsubscribe_url=unsubscribe_url,
    )


def payment_approved_user(*, payer_name, amount, method, source_label,
                          days_added=None, coverage_start=None, coverage_end=None,
                          excess=None, disconnect_at=None, view_url,
                          unsubscribe_url=None):
    """User 2 (auto) / User 3 (manual) — shared approved template."""
    coverage = None
    if coverage_start and coverage_end:
        coverage = f"{format_manila(coverage_start)} – {format_manila(coverage_end)}"
    return _render(
        subject="[Kuryente] Payment approved — timer extended",
        header_bg="#10B981", header_sub="Elec / water payment updates",
        pill_text="APPROVED", pill_bg="#D1FAE5", pill_color="#065F46",
        heading=f"Payment approved — thank you, {payer_name}",
        intro="Your payment was approved and your service timer has been extended. The new disconnect time is shown below.",
        rows=[("Amount", format_peso(amount)), ("Method", method),
              ("Source", source_label),
              ("Days added", f"{days_added} days" if days_added is not None else None),
              ("Coverage", coverage),
              ("Excess credited", format_peso(excess) if excess is not None else None),
              ("New disconnect time", format_manila(disconnect_at) or None)],
        cta_label="View my timer & bills", cta_url=view_url,
        unsubscribe_url=unsubscribe_url,
    )


def payment_rejected_user(*, payer_name, amount, method, reason=None,
                          submitted_at=None, disconnect_at=None, resubmit_url,
                          unsubscribe_url=None):
    """User 4 — payment rejected."""
    return _render(
        subject="[Kuryente] Payment rejected — please re-submit",
        header_bg="#DC2626", header_sub="Elec / water payment updates",
        pill_text="REJECTED", pill_bg="#FEE2E2", pill_color="#991B1B",
        heading=f"We could not verify your payment, {payer_name}",
        intro=("Your submitted payment was rejected and no days were added to your timer. "
               "Please check the reason below and submit a new, clear screenshot of your "
               "successful transaction. Please re-submit as soon as possible so your "
               "service is not interrupted."),
        rows=[("Amount submitted", format_peso(amount)), ("Method", method),
              ("Submitted", format_manila(submitted_at) or None),
              ("Current disconnect time", format_manila(disconnect_at) or None)],
        reason=reason or "The screenshot could not be verified. Please re-upload a clear screenshot showing the amount and reference number.",
        cta_label="Re-submit payment", cta_url=resubmit_url,
        unsubscribe_url=unsubscribe_url,
    )


def manual_recorded_user(*, amount, method, recorded_for, days_credited=None,
                         recorded_at=None, disconnect_at=None, view_url,
                         unsubscribe_url=None):
    """User 6 — manual payment recorded by admin."""
    return _render(
        subject="[Kuryente] Payment recorded — timer extended",
        header_bg="#4338CA", header_sub="Elec / water payment updates",
        pill_text="RECORDED", pill_bg="#E0E7FF", pill_color="#3730A3",
        heading="Payment recorded for your account",
        intro="A payment was manually recorded by the admin and your service timer has been extended. Details below — no action needed.",
        rows=[("Amount", format_peso(amount)), ("Method", method),
              ("Recorded for", recorded_for),
              ("Days credited", f"{days_credited} days" if days_credited is not None else None),
              ("Recorded on", format_manila(recorded_at) or None),
              ("New disconnect time", format_manila(disconnect_at) or None)],
        cta_label="View my timer & bills", cta_url=view_url,
        unsubscribe_url=unsubscribe_url,
    )


def disconnect_reminder_user(*, payer_name, days_left_label, disconnect_at=None,
                             daily_rate=None, pay_url, unsubscribe_url=None):
    """User 8 — disconnect approaching (days_left_label e.g. '1 day', '3 days')."""
    rows = [("Disconnect time", format_manila(disconnect_at) or None),
            ("Time remaining", days_left_label)]
    if daily_rate is not None:
        rows += [("Current daily rate", f"{format_peso(daily_rate)} / day"),
                 ("Est. for 7 days", format_peso(float(daily_rate) * 7)),
                 ("Est. for 10 days", format_peso(float(daily_rate) * 10))]
    return _render(
        subject=f"[Kuryente] Reminder: service disconnects in {days_left_label}",
        header_bg="#D97706", header_sub="Elec / water service reminders",
        pill_text=f"DISCONNECT IN {days_left_label.upper()}",
        pill_bg="#FEF3C7", pill_color="#92400E",
        heading=f"Your timer expires soon, {payer_name}" if payer_name else "Your timer expires soon",
        intro=("This is a friendly reminder that your current paid period is about to end. "
               "Please submit your next payment before the disconnect time below to avoid "
               "any interruption. Already paid? If your payment is still under review or "
               "you paid outside the app, please check your payment status in the app."),
        rows=rows,
        cta_label="Pay now", cta_url=pay_url,
        unsubscribe_url=unsubscribe_url,
    )


# ---------------------------------------------------------------- admin templates

def admin_payment_pending(*, payer_name, payer_email, amount, method, reference=None,
                          estimated_days=None, submitted_at=None, payment_id=None,
                          flagged_reason=None, admin_url):
    """Admin A1 — payment pending review (ACTION REQUIRED)."""
    return _render(
        subject="[Kuryente Admin] ACTION REQUIRED: new payment pending review",
        header_bg="#DC2626", header_sub="Payment review needed — Kuryente Admin",
        pill_text="ACTION REQUIRED", pill_bg="#FEE2E2", pill_color="#991B1B",
        heading="New payment pending review",
        intro="A user submitted a payment that could not be auto-verified. Please review the screenshot in the admin dashboard and approve or reject it.",
        rows=[("Payer", f"{payer_name} ({payer_email})"), ("Amount", format_peso(amount)),
              ("Method", method), ("Reference no.", reference),
              ("Estimated coverage", f"{estimated_days} days" if estimated_days is not None else None),
              ("Submitted", format_manila(submitted_at) or None),
              ("Payment ID", payment_id), ("Reason flagged", flagged_reason)],
        cta_label="Review in admin dashboard", cta_url=admin_url,
    )


def admin_payment_auto_approved(*, payer_name, payer_email, amount, method,
                                days_added=None, excess=None, disconnect_at=None,
                                payment_id=None, admin_url):
    """Admin A2 — payment auto-approved (FYI)."""
    return _render(
        subject="[Kuryente Admin] Payment auto-approved (FYI)",
        header_bg="#4338CA", header_sub="For your information — no action needed · Kuryente Admin",
        pill_text="FYI — AUTO-APPROVED", pill_bg="#E0E7FF", pill_color="#3730A3",
        heading="Payment auto-approved",
        intro="A GCash payment matched a transaction record and was auto-approved. The timer has been extended; no review is needed.",
        rows=[("Payer", f"{payer_name} ({payer_email})"), ("Amount", format_peso(amount)),
              ("Method", method),
              ("Days added", f"{days_added} days" if days_added is not None else None),
              ("Excess credited", format_peso(excess) if excess is not None else None),
              ("New disconnect time", format_manila(disconnect_at) or None),
              ("Payment ID", payment_id)],
        cta_label="Open admin dashboard", cta_url=admin_url,
    )


def admin_power_off(*, disconnect_at=None, grace_extension=None, checked_at=None,
                    last_payment_id=None, daily_rate=None, admin_url):
    """Admin A4 — power turned off, timer expired."""
    return _render(
        subject="[Kuryente Admin] Power turned off — timer expired",
        header_bg="#0F172A", header_sub="Switch / timer alert · Kuryente Admin",
        pill_text="SWITCH OFF", pill_bg="#F1F5F9", pill_color="#0F172A",
        heading="Power turned off — timer expired",
        intro=("The daily check found the paid timer (including any grace extension) has "
               "expired, and the switch was turned off. Service resumes automatically "
               "once a payment is approved."),
        rows=[("Disconnect threshold", format_manila(disconnect_at) or None),
              ("Grace extension", grace_extension),
              ("Switch action", "Turned OFF"),
              ("Checked at", format_manila(checked_at) or None),
              ("Last payment ID", last_payment_id),
              ("Daily rate at expiry", f"{format_peso(daily_rate)} / day" if daily_rate is not None else None)],
        cta_label="Open admin dashboard", cta_url=admin_url,
    )


# ---------------------------------------------------------------- unsubscribe page

_WAIVER_ITEMS = [
    "Kuryente App will stop sending email notifications to this address, including "
    "<strong>payment confirmations, payment rejections, and disconnect reminders</strong>.",
    "You remain responsible for monitoring your service timer, bills, and payment status inside the app.",
    "Kuryente App is <strong>not liable</strong> for missed payments or service disconnection "
    "resulting from opted-out notifications.",
    "You can re-subscribe at any time by contacting the admin via the support chat in the app.",
]


def unsubscribe_page_html(email: str = "", token: str = "", cancel_url: str = "",
                          state: str = "confirm") -> str:
    """Landing page reached after clicking Unsubscribe (waiver shown here).

    state: 'confirm' (waiver + POST form), 'done' (recorded), 'error' (bad token).
    """
    esc = lambda s: html.escape(str(s or ""), quote=True)
    waiver_items = "".join(f"<li>{item}</li>" for item in _WAIVER_ITEMS)
    waiver = (
        '<div style="background:#FFFBEB;border:1px solid #FDE68A;border-radius:8px;'
        'padding:16px 18px;margin:18px 0"><h2 style="color:#92400E;font-size:14px;margin:0 0 8px">'
        'Waiver — please read before confirming</h2>'
        '<p style="margin:0 0 8px">By confirming, you acknowledge and agree that:</p>'
        f'<ul style="margin:8px 0;padding-left:20px">{waiver_items}</ul></div>'
    )

    if state == "error":
        body_inner = (
            '<h1 style="color:#0F172A;font-size:20px;margin:0 0 8px">This unsubscribe link is invalid</h1>'
            '<p>The link may have expired or been altered. Nothing was changed. '
            'To unsubscribe, use the link in a recent Kuryente App email, or contact '
            'the admin via the support chat in the app.</p>'
        )
    elif state == "done":
        body_inner = (
            '<h1 style="color:#0F172A;font-size:20px;margin:0 0 8px">You have been unsubscribed</h1>'
            f'<p>Email notifications for <strong>{esc(email)}</strong> are now turned off, '
            'including payment confirmations, rejections, and disconnect reminders.</p>'
            + waiver
            + '<p>To re-subscribe, contact the admin via the support chat in the app.</p>'
        )
    else:  # confirm
        body_inner = (
            '<h1 style="color:#0F172A;font-size:20px;margin:0 0 8px">Unsubscribe from email notifications?</h1>'
            f'<p>You asked to stop email notifications for <strong>{esc(email)}</strong>.</p>'
            + waiver
            + '<form method="post" action="/unsubscribe/confirm">'
              f'<input type="hidden" name="email" value="{esc(email)}">'
              f'<input type="hidden" name="token" value="{esc(token)}">'
              '<button type="submit" style="background:#DC2626;color:#ffffff;border:0;'
              'font-weight:600;padding:12px 22px;border-radius:8px;font-size:14px;cursor:pointer">'
              'Confirm unsubscribe</button></form> '
            + (f'<a href="{esc(cancel_url)}" style="display:inline-block;background:#ffffff;'
               'color:#4338CA;border:1px solid #CBD5E1;text-decoration:none;font-weight:600;'
               'padding:12px 22px;border-radius:8px;font-size:14px">Keep receiving emails</a>'
               if cancel_url else "")
            + '<p style="color:#64748B;font-size:13px">Not your address? Close this page — nothing will change.</p>'
        )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kuryente App — Unsubscribe</title></head>
<body style="margin:0;background:#F8FAFC;font-family:Inter,Helvetica,Arial,sans-serif;color:#334155">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F8FAFC;margin:0">
<tr><td align="center" style="padding:16px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border:1px solid #E2E8F0;border-radius:12px;overflow:hidden">
<tr><td style="background:#4338CA;color:#ffffff;padding:22px 28px">
<div style="font-weight:700;font-size:18px">Kuryente App</div>
<div style="font-size:13px;opacity:.85">Email notification preferences</div></td></tr>
<tr><td style="padding:28px;color:#334155;font-size:14px;line-height:1.6">{body_inner}</td></tr>
<tr><td style="padding:18px 28px;font-size:12px;color:#94A3B8;border-top:1px solid #E2E8F0">Kuryente App · Automated notification preferences</td></tr>
</table></td></tr></table></body></html>"""
