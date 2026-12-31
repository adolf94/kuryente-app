import datetime
import json
import os
import tempfile
import math
import azure.functions as func
import logging

import pytz
from deps.automate_notif import send_notification
from deps.google_auth import verify_custom_jwt, has_scope
from deps.support_chat_ai import SupportChatManager
from deps.tuya import get_status, save_status_checkpoint, switch_device
from deps.textbee_sms import send_sms
from deps.email_notif import (notify_payer, notify_admin, notify_email, payer_name_email,
                              normalize_recipients, unsubscribe_url_for,
                              verify_unsubscribe_token, record_opt_out, reminder_stage)
from deps.email_templates import (payment_pending_user, payment_approved_user,
                                  payment_rejected_user, manual_recorded_user,
                                  disconnect_reminder_user, admin_payment_pending,
                                  admin_payment_auto_approved, admin_power_off,
                                  unsubscribe_page_html, format_manila)
from deps.cosmosdb import add_to_app, add_to_finance, check_notifs_gcash, compute_daily, create_monthly_bill, get_all_container, get_complete_bill, get_distinct_payer_emails, get_file_by_id, get_item_by_id, get_latest_from_container, get_masterbills_by_billdate, get_reading_by_date
from deps.google_ai import extract_bill_info, identify_img_transact_ai
from deps.azure_blob import get_file, upload_to_azure
from werkzeug.utils import secure_filename
from uuid_extensions import uuid7, uuid7str

from deps.util import get_disconnect_time
from httpblueprint import bp
app = func.FunctionApp()

app.register_functions(bp)

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', "jfif"}  # Allowed file types

cached_files = {}  # fileId -> {"data": <ai parsed response>, "cached_at": <utc datetime>}


def _file_cache_ttl():
    """How long a parsed AI response stays valid, in minutes (from the moment
    the AI responded)."""
    try:
        return float(os.environ.get("FILE_CACHE_TTL_MINUTES", "10"))
    except (TypeError, ValueError):
        return 10.0


def cache_ai_response(file_id, data):
    """Cache the parsed AI response; expiry is measured from when the AI
    responded, so slow AI completions still get the full TTL window."""
    cached_files[file_id] = {
        "data": data,
        "cached_at": datetime.datetime.now(datetime.UTC),
    }


def get_cached_ai_response(file_id):
    """Returns (data, None) on hit, or (None, 'expired' | 'not_found')."""
    entry = cached_files.get(file_id)
    if entry is None:
        return None, "not_found"
    if datetime.datetime.now(datetime.UTC) - entry["cached_at"] > datetime.timedelta(minutes=_file_cache_ttl()):
        del cached_files[file_id]
        return None, "expired"
    return entry["data"], None


def resolve_ai_response(file_id):
    """
    Resolves the parsed AI response for a fileId, preferring the in-memory cache
    and falling back to the parse persisted in the Files container (survives
    worker restarts and uploads whose AI call finished late).

    Returns (data, error_status) where error_status is None on success, else
    "expired" | "processing" (upload exists but AI has not responded yet) |
    "not_found".
    """
    data, status = get_cached_ai_response(file_id)
    if data is not None:
        return data, None

    record = get_file_by_id(file_id)
    if record is None:
        return None, "not_found"

    parsed = record.get("Parsed")
    if parsed is None:
        return None, "processing"

    parsed_at = record.get("ParsedAt")
    if parsed_at:
        age = datetime.datetime.now(datetime.UTC) - datetime.datetime.strptime(parsed_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
        if age > datetime.timedelta(minutes=_file_cache_ttl()):
            return None, "expired"

    cache_ai_response(file_id, parsed)
    return parsed, None


def persist_parsed_to_files(file_id, parsed):
    """Stores the parsed AI response on the Files record so confirm_payment can
    still resolve it after worker restarts or slow AI responses."""
    record = get_file_by_id(file_id)
    if record is None:
        logging.warning(f"persist_parsed_to_files: file record not found for {file_id}")
        return
    record["Parsed"] = parsed
    record["ParsedAt"] = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    add_to_finance("Files", record)

def _app_url(path: str) -> str:
    base = os.environ.get("APP_BASE_URL", "https://kuryente.adolfrey.com").rstrip("/")
    return base + path


def _unsubscribe_url(email: str):
    return unsubscribe_url_for(email, os.environ.get("APP_BASE_URL", "https://kuryente.adolfrey.com"))


def _request_value(req, name: str) -> str:
    try:
        value = req.form.get(name)
    except Exception:
        value = None
    return value or req.params.get(name) or ""


def unauthorized_response(reason: str):
    return func.HttpResponse(
        "",
        status_code=401,
        headers={"X-Auth-Reason": reason}
    )

def forbidden_response(scope: str):
    reason = f"User missing required scope: {scope}"
    return func.HttpResponse(
        "",
        status_code=403,
        headers={"X-Auth-Reason": reason}
    )

def allowed_file(filename):
    """Checks if the file extension is allowed."""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


@app.route(route="health", auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:

    return func.HttpResponse("ok", status_code=200)


@app.route(route="unsubscribe", methods=[func.HttpMethod.GET], auth_level=func.AuthLevel.ANONYMOUS)
def unsubscribe_page(req: func.HttpRequest) -> func.HttpResponse:
    # Landing page after clicking Unsubscribe in an email: waiver + confirm.
    email = (req.params.get("email") or "").strip().lower()
    token = req.params.get("token") or ""
    if not verify_unsubscribe_token(email, token):
        return func.HttpResponse(unsubscribe_page_html(state="error"), status_code=403, mimetype="text/html")
    return func.HttpResponse(
        unsubscribe_page_html(email=email, token=token, cancel_url=_app_url("/user")),
        mimetype="text/html")


@app.route(route="unsubscribe/confirm", methods=[func.HttpMethod.POST], auth_level=func.AuthLevel.ANONYMOUS)
def unsubscribe_confirm(req: func.HttpRequest) -> func.HttpResponse:
    email = (_request_value(req, "email") or "").strip().lower()
    token = _request_value(req, "token") or ""
    if not verify_unsubscribe_token(email, token):
        return func.HttpResponse(unsubscribe_page_html(state="error"), status_code=403, mimetype="text/html")
    if not record_opt_out(email):
        return func.HttpResponse(unsubscribe_page_html(state="error"), status_code=500, mimetype="text/html")
    return func.HttpResponse(
        unsubscribe_page_html(email=email, state="done", cancel_url=_app_url("/user")),
        mimetype="text/html")
@app.route(route="upload_proof", auth_level=func.AuthLevel.ANONYMOUS, methods=[func.HttpMethod.POST])
def upload_proof(req: func.HttpRequest) -> func.HttpResponse:
    #TODO : restrict filetype, filesize

    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    print(req.files["file"])
    file = req.files["file"]
    originalFileName = secure_filename(file.filename)
    if(allowed_file(originalFileName) == False):
            return func.HttpResponse(
                 json.dumps({
                "error": True,
                "message": "not allowed"
            }), mimetype="application/json", status_code=400)

    temp_file = tempfile.NamedTemporaryFile(delete=False)
    local_file_path = temp_file.name

    file.save(local_file_path)

    logging.info("file saved ")
    id = uuid7( as_type='str')
    fileId = id.replace("-","")
    fileType = originalFileName.split(".",1)[-1]
    blob_name = fileId + "." + fileType
    fileData = upload_to_azure(local_file_path, blob_name, mime=file.mimetype)



    record = {
        "id":id,
        "Container": 'transact-screenshots',
        "PartitionKey":"default",
        "Service": "blob",
        "OriginalFileName":originalFileName,
        "MimeType": file.mimetype ,
        "FileKey": blob_name,
        "Lines": [],
        "$type": "BlobFile",
        "App":"ai",
        "DateCreated": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Status":"Active"
    }
    add_to_finance("Files", record)


    ai_response = identify_img_transact_ai(localpath=local_file_path, file_record=record)

    ai_response["fileId"] = id
    cache_ai_response(id, ai_response)
    persist_parsed_to_files(id, ai_response)

    return func.HttpResponse(
        json.dumps(ai_response), mimetype="application/json", status_code=200)



            # if connection_string:
        #     blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        #     blob_client = blob_service_client.get_blob_client(container=container_name, blob_name=blob_name)


@app.route(route="files/{id}", methods=[func.HttpMethod.GET], auth_level=func.AuthLevel.ANONYMOUS)
def get_img_by_id(req: func.HttpRequest) -> func.HttpResponse:
    
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    

    id = req.route_params.get("id")
    item = get_file_by_id(id)
    if(item == None):
        return func.HttpResponse("", status_code=404)
    
    src = get_file(item)
    item["url"] = src


    return func.HttpResponse(json.dumps(item), mimetype="application/json", status_code=200)






@app.route(route="record_payment", methods=[func.HttpMethod.POST], auth_level=func.AuthLevel.ANONYMOUS)
def record_payment(req: func.HttpRequest) -> func.HttpResponse:
    
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    if not has_scope(user, "admin"):
        return forbidden_response("admin")
    
    body = req.get_json()

    new_item = {
        "id" : uuid7str(),
        "PartitionKey" : "default",
        "Status": "Approved",
        "DateAdded": datetime.datetime.now(tz=datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "File": body,
        "PaymentBy": body.get("PaymentBy") or body.get("paymentBy", ""),
        # Optional admin-entered recipients for the User 6 email (may be empty)
        "NotifyEmails": normalize_recipients(body.get("notifyEmails") or body.get("notify_emails") or [])
    }

    add_to_app("PaymentsUploads", new_item)

    current_timer = get_latest_from_container("TimerDetails")
    last_disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ")
    new_disconnect_time = last_disconnect_time + datetime.timedelta(days=body["days"])
    # coverage range this payment funds: from the previous cutoff to the new one
    new_item["CoverageStart"] = current_timer["DisconnectTime"]
    new_item["CoverageEnd"] = new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    new_item["CoverageRate"] = current_timer["Rate"]
    new_item["CoverageExcess"] = 0  # manual payments never compute excess
    new_item["CoverageCredit"] = 0  # days are entered manually, no prior credit is applied
    add_to_app("PaymentsUploads", new_item)
    new_daily = compute_daily()
    new_data = {
        "id": uuid7str(),
        "PartitionKey": "default",
        "DisconnectTime": new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "PaymentId": new_item["id"],
        "Rate": new_daily
    }
    switch_device(True)
    add_to_app("TimerDetails",new_data)

    # User 6: email explicitly listed notify recipients (optional; after persistence)
    for _email in new_item["NotifyEmails"]:
        notify_email(_email, lambda _email=_email: manual_recorded_user(
            amount=body.get("amount"), method=body.get("recipientBank", ""),
            recorded_for=new_item["PaymentBy"], days_credited=body.get("days"),
            recorded_at=new_item["DateAdded"], disconnect_at=new_data["DisconnectTime"],
            view_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(_email)))

    return func.HttpResponse(json.dumps({
        "timer" : new_data,
        "extend" : body["days"],
        "payment": new_item
    }), mimetype="application/json", status_code=200)


@app.route(route="upload_bill", auth_level=func.AuthLevel.ANONYMOUS,  methods=[func.HttpMethod.POST])
def upload_bill(req: func.HttpRequest) -> func.HttpResponse:
    #TODO : restrict filetype, filesize

    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    if not has_scope(user, "admin"):
        return forbidden_response("admin")
    
    print(req.files["file"])
    file = req.files["file"]
    originalFileName = secure_filename(file.filename)
    if('.' not in originalFileName or  originalFileName.rsplit('.', 1)[1].lower() != "pdf"):
            return func.HttpResponse(
                 json.dumps({
                "error": True,
                "message": "not allowed"
            }), mimetype="application/json", status_code=400)

    temp_file = tempfile.NamedTemporaryFile(delete=False)
    local_file_path = temp_file.name

    file.save(local_file_path)

    logging.info("file saved ")
    id = uuid7( as_type='str')
    fileType = originalFileName.split(".",1)[-1]
    ai_output = extract_bill_info(local_file_path)
    blob_name = ai_output["filename"]

    fileData = upload_to_azure(local_file_path, blob_name, mime=file.mimetype, container="bills")

    

    record = {
        "id":id,
        "Container": "bills",
        "PartitionKey":"default",
        "Service": "blob",
        "OriginalFileName":originalFileName,
        "MimeType": file.mimetype ,
        "FileKey": blob_name,
        "Lines": [],
        "$type": "BlobFile",
        "App":"ai",
        "DateCreated": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Status":"Active"
    }
    add_to_finance("Files", record)


    ai_output["file_id"] = id
    ai_output["id"] = f"{ai_output["year"]}|{id}"
    add_to_app("MasterBills", ai_output)

    
    return func.HttpResponse(json.dumps(ai_output), mimetype="application/json",status_code=200)


@app.route(route="decide_payment", auth_level=func.AuthLevel.ANONYMOUS, methods=["POST"])
def decide_payment(req: func.HttpRequest) -> func.HttpResponse:

    #validations
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    if not has_scope(user, "admin"):
        return forbidden_response("admin")

    body = req.get_json()
    item = get_item_by_id("PaymentsUploads", body["id"])
    if(item == None):
        return func.HttpResponse("", status_code=400)

    if(item["Status"] == "Approved"):
        return func.HttpResponse("", status_code=409)

    if(body["newStatus"] == "Approved"):
        item["Status"] = "Approved"
        current_timer = get_latest_from_container("TimerDetails")
        # optional rate override: apply this rate to the payment's coverage and
        # carry it forward for subsequent payments
        rate_override = None
        if body.get("rate") is not None:
            try:
                rate_override = float(body["rate"])
            except (TypeError, ValueError):
                return func.HttpResponse(json.dumps({"error": "rate must be a number"}), mimetype="application/json", status_code=400)
            if rate_override <= 0:
                return func.HttpResponse(json.dumps({"error": "rate must be greater than zero"}), mimetype="application/json", status_code=400)
            current_timer["Rate"] = rate_override
        last_disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ")
        days_to_add = math.floor(float(item["File"]["amount"]) / current_timer["Rate"])
        days_to_add = math.floor((float(item["File"]["amount"]) + current_timer.get("Excess",0)) / current_timer["Rate"])
        excess_amount = float(item["File"]["amount"]) - (current_timer["Rate"] * days_to_add)
        new_disconnect_time = get_disconnect_time(pytz.utc.localize(last_disconnect_time)) + datetime.timedelta(days=days_to_add)
        new_daily = compute_daily()
        new_data = {
            "id": uuid7str(),
            "PartitionKey": "default",
            "DisconnectTime": new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "PaymentId": item["id"],
            "Excess":excess_amount,
            "Rate": rate_override if rate_override is not None else new_daily
        }
        switch_device(True)
        item["Days"] = days_to_add
        # coverage range this payment funds: from the previous cutoff to the new one
        item["CoverageStart"] = current_timer["DisconnectTime"]
        item["CoverageEnd"] = new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        item["CoverageRate"] = current_timer["Rate"]
        item["CoverageExcess"] = excess_amount
        item["CoverageCredit"] = current_timer.get("Excess", 0)
        add_to_app("TimerDetails",new_data)

    else:
        new_data = None
        days_to_add = 0
        item["Status"] = "Rejected"
        item["Reason"] = "" if "reason" not in body else body["reason"]

    add_to_app("PaymentsUploads", item)

    # Email notifications (after persistence; failures never affect the response)
    _payer_name, _payer_email = payer_name_email(item)
    _file = item.get("File") or {}
    if item["Status"] == "Approved":
        notify_payer(item, lambda: payment_approved_user(
            payer_name=_payer_name, amount=_file.get("amount"),
            method=_file.get("recipientBank", ""), source_label="Manual review",
            days_added=item.get("Days", days_to_add),
            coverage_start=item.get("CoverageStart"), coverage_end=item.get("CoverageEnd"),
            excess=item.get("CoverageExcess"),
            disconnect_at=(new_data or {}).get("DisconnectTime"),
            view_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(_payer_email)))
    elif item["Status"] == "Rejected":
        notify_payer(item, lambda: payment_rejected_user(
            payer_name=_payer_name, amount=_file.get("amount"),
            method=_file.get("recipientBank", ""), reason=item.get("Reason") or None,
            submitted_at=item.get("DateAdded"),
            disconnect_at=current_timer.get("DisconnectTime"),
            resubmit_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(_payer_email)))

    return func.HttpResponse(json.dumps({
        "timer" : new_data,
        "extend" : days_to_add,
        "payment": item
    }), mimetype="application/json", status_code=200)


@app.route(route="payments", methods=[func.HttpMethod.GET], auth_level=func.AuthLevel.ANONYMOUS)
def payments(req:func.HttpRequest) -> func.HttpResponse:

    #validations
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    
    
    items = get_all_container("PaymentsUploads")

    # Backfill coverage ranges for payments approved before CoverageStart/CoverageEnd
    # was stored. Each approved payment maps to a TimerDetails entry; its coverage
    # starts at the previous entry's DisconnectTime and ends at its own.
    timers = [t for t in get_all_container("TimerDetails") if t.get("DisconnectTime")]
    timers.sort(key=lambda t: t["DisconnectTime"])
    coverages = {}
    prev_end = None
    prev_excess = None
    for t in timers:
        end = t["DisconnectTime"]
        pid = t.get("PaymentId")
        if pid and pid not in coverages:
            coverages[pid] = {
                **({"CoverageStart": prev_end} if prev_end else {}),
                "CoverageEnd": end,
                **({"CoverageRate": t["Rate"]} if t.get("Rate") is not None else {}),
                **({"CoverageExcess": t["Excess"]} if t.get("Excess") is not None else {}),
                **({"CoverageCredit": prev_excess} if prev_excess else {})
            }
        prev_end = end
        prev_excess = t.get("Excess")

    for item in items:
        if item.get("Status") != "Approved":
            continue
        if "CoverageEnd" in item:
            continue
        cov = coverages.get(item["id"])
        if cov:
            item.update(cov)

    return func.HttpResponse(json.dumps(items), mimetype="application/json", status_code=200)


@app.route(route="retry_payment", methods=[func.HttpMethod.POST], auth_level=func.AuthLevel.ANONYMOUS)
def retry_payment(req: func.HttpRequest) -> func.HttpResponse:
    """
    Lets the user re-trigger the realtime GCash check for a payment they just
    uploaded, instead of waiting for manual validation.
    """
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    body = req.get_json()
    item = get_item_by_id("PaymentsUploads", body["id"])
    if item is None:
        return func.HttpResponse(json.dumps({"error": "Payment not found."}), mimetype="application/json", status_code=404)

    if item.get("Status") != "Pending":
        return func.HttpResponse(json.dumps({"error": "Only pending payments can be retried."}), mimetype="application/json", status_code=409)

    file_data = item.get("File") or {}
    if "gcash" not in str(file_data.get("recipientBank", "")).lower():
        return func.HttpResponse(json.dumps({"error": "Realtime check is only available for GCash payments."}), mimetype="application/json", status_code=400)

    # only applicable to payments that were just uploaded
    window_minutes = int(os.environ.get("PAYMENT_RETRY_WINDOW_MINUTES", "30"))
    date_added = datetime.datetime.strptime(item["DateAdded"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    if datetime.datetime.now(datetime.UTC) - date_added > datetime.timedelta(minutes=window_minutes):
        return func.HttpResponse(json.dumps({"error": f"The realtime check is only available within {window_minutes} minutes of uploading. Please wait for manual validation."}), mimetype="application/json", status_code=410)

    # anti-spam: one retry per minute
    last_retry = item.get("LastRetryAt")
    if last_retry:
        last = datetime.datetime.strptime(last_retry, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
        if datetime.datetime.now(datetime.UTC) - last < datetime.timedelta(minutes=1):
            return func.HttpResponse(json.dumps({"error": "Please wait a minute before retrying."}), mimetype="application/json", status_code=429)

    item["LastRetryAt"] = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    item["RetryCount"] = item.get("RetryCount", 0) + 1

    new_timer = None
    try:
        result = list(check_notifs_gcash(file_data))
    except Exception as ex:
        logging.warning(f"retry_payment realtime check failed: {ex}")
        item["Reason"] = f"Realtime check failed ({item['RetryCount']} attempt(s)). needs verification"
    else:
        if len(result) == 1:
            new_timer = approve_payment_and_extend(item, notif=result[0])
            item["Reason"] = f"Confirmed via realtime check ({item['RetryCount']} attempt(s))"
            send_sms(os.environ["SMS_NUMBER"], f"FYI: New payment ({file_data.get('recipientBank')}) from kuryente-app has been auto approved via retry!---{item['id']}")
        else:
            item["Reason"] = f"Found {len(result)} matching the payment. needs verification (retried {item['RetryCount']}x)"
    add_to_app("PaymentsUploads", item)

    # User 2 + Admin A2 on retry auto-approval (after persistence)
    if new_timer is not None:
        _payer_name, _payer_email = payer_name_email(item)
        _file = item.get("File") or {}
        notify_payer(item, lambda: payment_approved_user(
            payer_name=_payer_name, amount=_file.get("amount"),
            method=_file.get("recipientBank", ""), source_label="Auto-verified (GCash match)",
            days_added=item.get("Days"),
            coverage_start=item.get("CoverageStart"), coverage_end=item.get("CoverageEnd"),
            excess=item.get("CoverageExcess"),
            disconnect_at=new_timer["DisconnectTime"],
            view_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(_payer_email)))
        notify_admin(lambda: admin_payment_auto_approved(
            payer_name=_payer_name, payer_email=_payer_email,
            amount=_file.get("amount"), method=_file.get("recipientBank", ""),
            days_added=item.get("Days"), excess=item.get("CoverageExcess"),
            disconnect_at=new_timer["DisconnectTime"], payment_id=item["id"],
            admin_url=_app_url("/admin")))

    return func.HttpResponse(json.dumps({"data": item, "new_timer": new_timer}), mimetype="application/json", status_code=200)


@app.route(route="bills", methods=[func.HttpMethod.GET], auth_level=func.AuthLevel.ANONYMOUS)
def bills(req:func.HttpRequest) -> func.HttpResponse:

    #validations
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    
  
    items = get_all_container("Bills")
    return func.HttpResponse(json.dumps(items), mimetype="application/json", status_code=200)


@app.route(route="master_bills", methods=[func.HttpMethod.GET], auth_level=func.AuthLevel.ANONYMOUS)
def master_bills(req:func.HttpRequest) -> func.HttpResponse:

    #validations
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    
    
    items = get_all_container("MasterBills")
    return func.HttpResponse(json.dumps(items), mimetype="application/json", status_code=200)


# @app.route(route="trigger_status_checkpoint", auth_level=func.AuthLevel.ANONYMOUS)
# def test_sms(req: func.HttpRequest) -> func.HttpResponse:
#     save_status_checkpoint()
#     return func.HttpResponse("ok", status_code=200)

@app.route(route="readings",methods=[func.HttpMethod.GET],  auth_level=func.AuthLevel.ANONYMOUS)
def readings(req: func.HttpRequest) -> func.HttpResponse:
    
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    items = get_all_container("Readings")
    return func.HttpResponse(json.dumps(items),mimetype="application/json",  status_code=200)

@app.route(route="create_bill", methods=["GET"],auth_level=func.AuthLevel.ANONYMOUS)
def create_bill(req:func.HttpRequest) -> func.HttpResponse:
    date = req.params.get('date')
    bill = create_monthly_bill(date)

    latest_timer = get_latest_from_container("TimerDetails")
    new_daily = compute_daily(bill)
    latest_timer["Rate"] = new_daily
    add_to_app("TimerDetails",latest_timer)

    return func.HttpResponse(json.dumps(bill),mimetype="application/json",  status_code=200)


@app.route(route="update_rate", methods=[func.HttpMethod.POST], auth_level=func.AuthLevel.ANONYMOUS)
def update_rate(req: func.HttpRequest) -> func.HttpResponse:
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)

    if not has_scope(user, "admin"):
        return forbidden_response("admin")

    body = req.get_json()
    try:
        new_rate = float(body["rate"])
    except (KeyError, TypeError, ValueError):
        return func.HttpResponse(json.dumps({"error": "rate is required and must be a number"}), mimetype="application/json", status_code=400)
    if new_rate <= 0:
        return func.HttpResponse(json.dumps({"error": "rate must be greater than zero"}), mimetype="application/json", status_code=400)

    latest_timer = get_latest_from_container("TimerDetails")
    latest_timer["Rate"] = new_rate
    add_to_app("TimerDetails", latest_timer)

    return func.HttpResponse(json.dumps(latest_timer), mimetype="application/json", status_code=200)


@app.route(route="add_reading", auth_level=func.AuthLevel.ANONYMOUS)
def add_reading(req: func.HttpRequest) -> func.HttpResponse:
    
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    if not has_scope(user, "admin"):
        return forbidden_response("admin")
    
    body = req.get_json()
    after = get_reading_by_date(body["date"], body["type"], "asc")
    before = get_reading_by_date(body["date"], body["type"], "desc")
    if "id" not in body: body["id"] =  uuid7str()
    body["PartitionKey"] = "default"

    if(body["reading"] is not None and body["reading"] > 0):
        if(body["consumption"] is not None and before is not None and before["reading"] != 0):
            prev = int(before["reading"])
            body["consumption"] = int(body["reading"]) - prev
    add_to_app("Readings", body)
    
    if(after is not None):
        #update after
        if(after["consumption"] is not None):
            prev = int(body["reading"])
            after["consumption"] = int(after["reading"]) - prev
            add_to_app("Readings", after)

    return func.HttpResponse(json.dumps(body),mimetype="application/json",  status_code=201)



def approve_payment_and_extend(payment, notif=None):
    """
    Marks a payment as Approved, records the matching ingestion notif (if given),
    extends the disconnect timer, switches the device on, and returns the new
    TimerDetails entry.
    """
    current_timer = get_latest_from_container("TimerDetails")
    last_disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ")
    days_to_add = math.floor((float(payment["File"]["amount"]) + current_timer.get("Excess", 0)) / current_timer["Rate"])
    excess_amount = float(payment["File"]["amount"]) - (current_timer["Rate"] * days_to_add)
    new_disconnect_time = get_disconnect_time(pytz.utc.localize(last_disconnect_time)) + datetime.timedelta(days=days_to_add)

    payment["Days"] = days_to_add
    payment["Status"] = "Approved"
    # coverage range this payment funds: from the previous cutoff to the new one
    payment["CoverageStart"] = current_timer["DisconnectTime"]
    payment["CoverageEnd"] = new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    payment["CoverageRate"] = current_timer["Rate"]
    payment["CoverageExcess"] = excess_amount
    payment["CoverageCredit"] = current_timer.get("Excess", 0)
    if notif is not None:
        payment["notif"] = notif

    new_data = {
        "id": uuid7str(),
        "PartitionKey": "default",
        "DisconnectTime": new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "PaymentId": payment["id"],
        "Excess": excess_amount,
        "Rate": compute_daily()
    }
    switch_device(True)
    add_to_app("TimerDetails", new_data)
    return new_data


@app.route(route="confirm_payment", auth_level=func.AuthLevel.ANONYMOUS)
def confirm_payment(req: func.HttpRequest) -> func.HttpResponse:



    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    body = req.get_json()
    if user is None:
        return unauthorized_response(error)
    
    added_by = { 
        "name" : user.get("name") or user.get("email") or user.get("userId") or "Anonymous User",
        "email" : user.get("email") or "no-email@kuryente.app"
    }
    ai_data, file_status = resolve_ai_response(body["fileId"])
    if ai_data is None:
        messages = {
            "expired": "File information has expired. Please upload the payment screenshot again.",
            "processing": "The payment screenshot is still being processed. Please try again in a few seconds.",
            "not_found": "File information is not found. Please upload the payment screenshot again.",
        }
        return func.HttpResponse(json.dumps({"error": messages.get(file_status, "File information is not found or expired. Please try again.")}), mimetype="application/json", status_code=409 if file_status == "processing" else 400)

    #verify for same reference id
    if(ai_data["isValid"] == False):
        return func.HttpResponse(json.dumps({"error": "File information is not found or expired. Please try again."}), mimetype="application/json", status_code=400)

    
    current_timer = get_latest_from_container("TimerDetails")

    ai_data["days"] = math.floor(float(ai_data["amount"]) / current_timer["Rate"])

    if(ai_data["recipientBank"].lower().find("gcash") == -1):
        id = uuid7str()
        data = {
            "File": ai_data,
            "PaymentBy": added_by,
            "Days":ai_data["days"],
            "id": id,
            "DateAdded": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "Status": "Pending",
            "PartitionKey":"default"
        }
         #notif
        add_to_app("PaymentsUploads", data)
        last_disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ")

        if("ExtendedTimer" not in current_timer):
            extended = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1,hours=10)
            extended = extended.replace(hour=6,minute=0,second=0)
            current_timer["ExtendedTimer"] = extended.strftime("%Y-%m-%dT%H:%M:%SZ")
            add_to_app("TimerDetails",current_timer)
            switch_device(True)


        send_sms(os.environ["SMS_NUMBER"],f"ACTION REQUIRED: New payment ({ai_data["recipientBank"]}) from kuryente-app is in for review!---{id}")
        notify_payer(data, lambda: payment_pending_user(
            payer_name=added_by["name"], amount=ai_data.get("amount"),
            method=ai_data.get("recipientBank", ""), reference=ai_data.get("reference"),
            estimated_days=ai_data.get("days"), submitted_at=data["DateAdded"],
            view_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(added_by["email"])))
        notify_admin(lambda: admin_payment_pending(
            payer_name=added_by["name"], payer_email=added_by["email"],
            amount=ai_data.get("amount"), method=ai_data.get("recipientBank", ""),
            reference=ai_data.get("reference"), estimated_days=ai_data.get("days"),
            submitted_at=data["DateAdded"], payment_id=id,
            flagged_reason="Non-GCash payment requires manual review",
            admin_url=_app_url("/admin")))
        output = {
                "data": data,
                "new_timer" : current_timer
            }
        return func.HttpResponse(json.dumps(output),mimetype="application/json",  status_code=200)

    else:
        result = check_notifs_gcash(ai_data)
        current_timer = get_latest_from_container("TimerDetails")
        result = list(result)
        count = len(result)
        new_data = None
        if(count == 1):
            id = uuid7str()

            data = {
                "id": uuid7str(),
                "File": ai_data,
                "PaymentBy": added_by,
                "DateAdded": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "notif": result[0],
                "Days":ai_data["days"],
                "Status": "Approved",
                "PartitionKey":"default"
            }
            send_sms(os.environ["SMS_NUMBER"],f"FYI: New payment ({ai_data["recipientBank"]}) from kuryente-app has been auto approved!---{id}")


            last_disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ")
            days_to_add = math.floor((float(ai_data["amount"]) + current_timer.get("Excess",0)) / current_timer["Rate"])
            excess_amount = float(ai_data["amount"]) - (current_timer["Rate"] * days_to_add)
            new_disconnect_time = get_disconnect_time(pytz.utc.localize(last_disconnect_time)) + datetime.timedelta(days=days_to_add)
            
            new_daily = compute_daily()
            new_data = {
                "id": uuid7str(),
                "PartitionKey": "default",
                "DisconnectTime": new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "PaymentId": data["id"],
                "Excess": excess_amount,
                "Rate": new_daily
            }
            switch_device(True)
            add_to_app("TimerDetails",new_data)
            # coverage range this payment funds: from the previous cutoff to the new one
            data["CoverageStart"] = current_timer["DisconnectTime"]
            data["CoverageEnd"] = new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ")
            data["CoverageRate"] = current_timer["Rate"]
            data["CoverageExcess"] = excess_amount
            data["CoverageCredit"] = current_timer.get("Excess", 0)
            add_to_app("PaymentsUploads", data)
            notify_payer(data, lambda: payment_approved_user(
                payer_name=added_by["name"], amount=ai_data.get("amount"),
                method=ai_data.get("recipientBank", ""), source_label="Auto-verified (GCash match)",
                days_added=days_to_add, coverage_start=data.get("CoverageStart"),
                coverage_end=data.get("CoverageEnd"), excess=excess_amount,
                disconnect_at=new_data["DisconnectTime"], view_url=_app_url("/user"),
                unsubscribe_url=_unsubscribe_url(added_by["email"])))
            notify_admin(lambda: admin_payment_auto_approved(
                payer_name=added_by["name"], payer_email=added_by["email"],
                amount=ai_data.get("amount"), method=ai_data.get("recipientBank", ""),
                days_added=days_to_add, excess=excess_amount,
                disconnect_at=new_data["DisconnectTime"], payment_id=data["id"],
                admin_url=_app_url("/admin")))
            # if(last_disconnect_time > datetime.datetime.now(datetime.UTC)):
            #     last_disconnect_time = datetime.datetime.now(datetime.UTC)

        else:
            id = uuid7str()

            data = {
                "File": ai_data,
                "id": id,
                "PaymentBy": added_by,
                "Reason": f"Found {count} matching the payment. needs verification",
                "Days":ai_data["days"],
                "DateAdded": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "Status": "Pending",
                "PartitionKey":"default"
            }

            last_disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ")
            new_disconnect_time = last_disconnect_time + datetime.timedelta(days=1)
            current_timer["ExtendedTimer"] = new_disconnect_time.strftime("%Y-%m-%dT%H:%M:%SZ")


            add_to_app("TimerDetails",current_timer)
            #notif
            add_to_app("PaymentsUploads", data)
            send_sms(os.environ["SMS_NUMBER"],f"ACTION REQUIRED: New payment ({ai_data["recipientBank"]}) from kuryente-app is in for review!---{id}")
            notify_payer(data, lambda: payment_pending_user(
                payer_name=added_by["name"], amount=ai_data.get("amount"),
                method=ai_data.get("recipientBank", ""), reference=ai_data.get("reference"),
                estimated_days=ai_data.get("days"), submitted_at=data["DateAdded"],
                view_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(added_by["email"])))
            notify_admin(lambda: admin_payment_pending(
                payer_name=added_by["name"], payer_email=added_by["email"],
                amount=ai_data.get("amount"), method=ai_data.get("recipientBank", ""),
                reference=ai_data.get("reference"), estimated_days=ai_data.get("days"),
                submitted_at=data["DateAdded"], payment_id=id,
                flagged_reason=data.get("Reason"),
                admin_url=_app_url("/admin")))



        output = {
                "data": data,
                "new_timer" : None if new_data is None else new_data
            }
        return func.HttpResponse(json.dumps(output),mimetype="application/json",  status_code=200)


@app.route(route="masterbills/{date}", methods=[func.HttpMethod.GET], auth_level=func.AuthLevel.ANONYMOUS)
def get_master_bills(req:func.HttpRequest) -> func.HttpResponse:
    

    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    
    date = req.route_params.get("date")

    result = get_masterbills_by_billdate(date)
    return func.HttpResponse(json.dumps(result), status_code=200,mimetype="application/json" )



@app.route(route="support_ai/chat", auth_level=func.AuthLevel.ANONYMOUS, methods=[func.HttpMethod.POST])
def chat_with_ai(req:func.HttpRequest) -> func.HttpResponse:

    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    
    body = req.get_json()

    chat_id = body.get("chat_id", "")

    chat_client = SupportChatManager(user.get("userId") or user.get("sub") or "unknown")

    message = body.get("message", "")
    if(message == ""): return func.HttpResponse(status_code=400)
    response, new_id, escalated = chat_client.chat(message, chat_id)

    if("i-PM si Kuya AR sa" in response and escalated == False):
        chat_client.notif_escalation(user.get("name") or user.get("userId") or user.get("sub") or "Unknown User")

    
    output = {
        "response": response,
        "chat_id": new_id
    }
    return func.HttpResponse(json.dumps(output), status_code=200,mimetype="application/json" )
    

def run_turn_off_check() -> dict:
    """Daily timer check: disconnect reminders (User 8), power-off SMS +
    Admin A4 email on expiry. Called by the timer trigger (to be replaced
    by homelab-cron-agent) and by POST /turn_off_check. Returns a summary
    dict for the HTTP response / logs."""

    save_status_checkpoint()


    current_timer = get_latest_from_container("TimerDetails")
    disconnect_time = datetime.datetime.strptime(current_timer["DisconnectTime"], "%Y-%m-%dT%H:%M:%SZ").astimezone(datetime.timezone.utc)
    
    threshold_time = disconnect_time
    if "ExtendedTimer" in current_timer:
        extended_time = datetime.datetime.strptime(current_timer["ExtendedTimer"], "%Y-%m-%dT%H:%M:%SZ").astimezone(datetime.timezone.utc)
        if extended_time > threshold_time:
            threshold_time = extended_time

    now = datetime.datetime.now(datetime.UTC)
    threshold_iso = threshold_time.strftime("%Y-%m-%dT%H:%M:%SZ")

    # User 8: disconnect reminders at 3d / 1d (deduped per threshold on this record)
    stage = reminder_stage(now, threshold_time, current_timer.get("ReminderSent"))
    if stage:
        _label = "1 day" if stage == "1d" else "3 days"
        _recipients = get_distinct_payer_emails()
        if not _recipients:
            logging.warning("disconnect reminder (%s) skipped: no known payer emails", stage)
        else:
            _sent_count = 0
            for _email, _name in _recipients.items():
                if notify_email(_email, lambda _email=_email, _name=_name: disconnect_reminder_user(
                        payer_name=_name, days_left_label=_label,
                        disconnect_at=threshold_iso, daily_rate=current_timer.get("Rate"),
                        pay_url=_app_url("/user"), unsubscribe_url=_unsubscribe_url(_email))):
                    _sent_count += 1
            _sent_map = dict(current_timer.get("ReminderSent") or {})
            _sent_map[stage] = threshold_iso
            current_timer["ReminderSent"] = _sent_map
            add_to_app("TimerDetails", current_timer)
            logging.info("disconnect reminder %s for threshold %s: sent to %d/%d recipients",
                         stage, threshold_iso, _sent_count, len(_recipients))

    if threshold_time <= now:
        send_sms(os.environ.get("SMS_NUMBER"), "KURYENTEAPP: Switch was turned off due to expiration of timer.")
        switch_device(False)
        # Admin A4: email once per threshold (SMS/device behavior above unchanged)
        if current_timer.get("PowerOffNotifiedFor") != threshold_iso:
            _grace = format_manila(threshold_time) if "ExtendedTimer" in current_timer and threshold_time > disconnect_time else "None"
            if notify_admin(lambda: admin_power_off(
                    disconnect_at=threshold_iso, grace_extension=_grace,
                    checked_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    last_payment_id=current_timer.get("PaymentId"),
                    daily_rate=current_timer.get("Rate"), admin_url=_app_url("/admin"))):
                current_timer["PowerOffNotifiedFor"] = threshold_iso
                add_to_app("TimerDetails", current_timer)

    logging.info('Python timer trigger function executed.')
    return {"threshold": threshold_iso, "reminder_stage": stage,
            "expired": threshold_time <= now}


@app.timer_trigger(schedule="0 5 6 * * *", arg_name="myTimer", run_on_startup=False,
              use_monitor=False)
def turn_off_trigger(myTimer: func.TimerRequest) -> None:
    # TODO(cron-agent cutover): remove once homelab-cron-agent job is verified;
    # /turn_off_check below is the replacement entry point.
    run_turn_off_check()


@app.route(route="turn_off_check", methods=[func.HttpMethod.POST], auth_level=func.AuthLevel.ANONYMOUS)
def turn_off_check(req: func.HttpRequest) -> func.HttpResponse:
    # Invoked by homelab-cron-agent (arauth: client_credentials bearer with
    # the `cron` scope for this API's audience). Host auth is ANONYMOUS so
    # the bearer reaches the handler; the check happens here.
    user, error = verify_custom_jwt(req.headers.get("Authorization"))
    if user is None:
        return unauthorized_response(error)
    if not has_scope(user, "cron"):
        return forbidden_response("cron")
    result = run_turn_off_check()
    return func.HttpResponse(json.dumps({"ok": True, **result}),
                             mimetype="application/json", status_code=200)