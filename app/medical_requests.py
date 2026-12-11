"""Medical information workflow on the existing, versioned processing route.

Each submission freezes an answer and immutable DocumentVersion references.
The route JSON is assigned as a whole, so history and state share one CAS write.
"""
from copy import deepcopy
from datetime import date, datetime

from fastapi import HTTPException
from sqlalchemy.orm import joinedload

from app import crud
from app.audit import log_audit
from app.concurrency import lock_snapshot_inputs, require_version
from app.message_contacts import prepare_message_contacts
from app.message_intake import flag, text
from app.models import (Attachment, ContractContact, DocumentVersion, Product,
                        SafetyReportRoute, SafetyReportRouteDocument, User, utcnow)
from app.rbac import permission_codes_for_user


KEY = "medical_workflow"
PHASES = {"draft": "Answer preparation", "review": "Answer review",
          "approved": "Approved, awaiting response", "closed": "Request completed"}
EVENTS = {"save": "Changes saved", "submit": "Answer submitted for review",
          "return": "Answer returned for revision", "revise": "New answer revision opened",
          "approve": "Answer approved", "complete": "Response recorded and request completed"}
CHANNELS = {"email": "Email", "phone": "Phone", "post": "Postal mail", "other": "Other"}
GROUPS = ("question", "answer", "proof")


def is_information_request(route):
    return route.route_kind == "medical" and (route.details or {}).get("request_type") not in {"followup", "regulatory"}


def get_route(db, identifier):
    route = db.query(SafetyReportRoute).filter_by(id=identifier, is_deleted=False, is_active=True).first()
    if not route or route.report.is_deleted or not is_information_request(route):
        raise HTTPException(404, "Medical request not found.")
    return route


def person_name(user):
    return (user.full_name or user.login or "") if user else ""


def state_for(route):
    details, report = route.details or {}, route.report
    if isinstance(details.get(KEY), dict):
        return deepcopy(details[KEY])
    source = details.get("person_source") or "sender"
    state = {
        "phase": "draft", "revision": 1, "question": details.get("question") or "",
        "product_ids": details.get("product_ids", []) if details.get("products_overridden") else report.product_ids,
        "person_source": source, "contact_id": details.get("contact_id") or
            (getattr(report, source + "_contact_id", None) if source in {"sender", "reporter"} else None),
        "name": details.get("name") or getattr(report, source + "_name", "") or "",
        "email": details.get("email") or getattr(report, source + "_email", "") or "",
        "phone": details.get("phone") or getattr(report, source + "_phone", "") or "",
        "owner_id": "", "due_date": details.get("due_date") or "", "draft": "", "references": "",
        "reviewer_id": "", "review_notes": "", "submitted_at": "", "approved_at": "", "approved_by": "",
        "recipient": "", "channel": "email", "destination": "", "sent_date": "", "send_note": "",
        "completed_at": "", "versions": [], "history": [],
        "files": {"question": [link.attachment_id for link in route.document_links if not link.is_deleted],
                  "answer": [], "proof": []},
    }
    return state


def optional_date(value):
    try:
        return date.fromisoformat(value).isoformat() if value else ""
    except ValueError:
        raise ValueError("Enter a valid date.") from None


def require_user(db, identifier, *, approval=False):
    if not identifier:
        return None
    user = db.get(User, identifier)
    if not user or user.is_deleted or not user.is_active:
        raise ValueError("Selected user is unavailable. Refresh the user list.")
    if approval and "approve" not in permission_codes_for_user(user):
        raise ValueError("The selected reviewer does not have approval permission.")
    return user


def file_records(db, route, identifiers, *, require_file=False):
    """Pin the actual immutable bytes, not the registry record's moving head."""
    from app.routers.placeholders import resolve_document_path
    records = []
    for identifier in dict.fromkeys(identifiers):
        document = db.get(Attachment, identifier)
        if not document or document.is_deleted or document.safety_report_id != route.safety_report_id:
            raise ValueError("An attachment is unavailable or belongs to another message.")
        version = db.query(DocumentVersion).filter_by(attachment_id=identifier, is_deleted=False).order_by(
            DocumentVersion.created_at.desc(), DocumentVersion.id.desc()).first()
        if version is None:
            version = crud.create_document_version_snapshot(db, document)
        file_path = resolve_document_path(version.storage_path)
        if require_file and (not file_path or not file_path.is_file()):
            raise ValueError("The answer file is unavailable. Upload a file or enter the answer text.")
        records.append({"id": identifier, "version_id": version.id, "file_name": version.file_name,
                        "checksum": version.checksum_sha256, "size": version.file_size_bytes})
    return records


def shown_files(db, route, state):
    result = {}
    frozen = state["versions"][-1] if state["versions"] and state["phase"] != "draft" else None
    for group in GROUPS:
        if frozen and group in {"answer", "question"}:
            result[group] = deepcopy(frozen["files"][group])
        elif state.get("response") and group == "proof":
            result[group] = deepcopy(state["response"]["proof"])
        else:
            result[group] = []
            for identifier in state["files"][group]:
                document = db.get(Attachment, identifier)
                if document and not document.is_deleted:
                    version = next((v for v in document.versions if not v.is_deleted), None)
                    result[group].append({"id": document.id, "version_id": version.id if version else "",
                                          "file_name": document.file_name, "size": document.file_size_bytes})
    return result


def save_files(db, route, state, form, actor_id, permissions, groups, *, document_prefix="medical"):
    from app.config import get_settings
    from app.routers.placeholders import store_document_file, validate_upload_name
    total = 0
    for group in groups:
        # Explicit lists allow removal from a draft, never from a historical version.
        if form.get(group + "_files_present"):
            identifiers = list(dict.fromkeys(form.getlist(group + "_attachment_ids")))
            file_records(db, route, identifiers)
            state["files"][group] = identifiers
        for upload in form.getlist(group + "_files"):
            if not hasattr(upload, "file") or not upload.filename:
                continue
            if "upload" not in permissions:
                raise HTTPException(403, "File upload permission is required.")
            filename = validate_upload_name(upload.filename)
            upload.file.seek(0, 2)
            total += upload.file.tell()
            upload.file.seek(0)
            if total > get_settings().max_upload_bytes:
                raise ValueError("The total size of attachments exceeds the upload limit.")
            stored = store_document_file(upload)
            document = crud.create_attachment(db, file_name=filename, safety_report_id=route.safety_report_id,
                related_object_type="SafetySource", related_object_id=route.safety_report_id,
                document_type=document_prefix + "_" + group, attachment_type=document_prefix + "_" + group,
                mime_type=upload.content_type, uploaded_by_user_id=actor_id, commit=False, **stored)
            state["files"][group].append(document.id)


def pinned_document(db, identifier):
    """A frozen medical answer must retain its evidence in the shared registry."""
    links = db.query(SafetyReportRouteDocument).options(joinedload(SafetyReportRouteDocument.route)).filter_by(
        attachment_id=identifier, is_deleted=False).all()
    for link in links:
        state = (link.route.details or {}).get(KEY) or {}
        frozen = [files for version in state.get("versions", []) for files in version.get("files", {}).values()]
        frozen.append((state.get("response") or {}).get("proof", []))
        if any(file.get("id") == identifier for group in frozen for file in group):
            return True
    return False


def assign_state(db, route, state, actor, action):
    old = deepcopy(route.details or {})
    phase = state["phase"]
    owner = db.get(User, state["owner_id"]) if state.get("owner_id") else None
    state["history"].append({"action": action, "at": utcnow().isoformat(), "actor_id": actor.id,
                             "actor": person_name(actor), "revision": state["revision"],
                             "note": state.get("review_notes", "") if action in {"return", "approve"} else ""})
    details = {**old, KEY: state, "question": state["question"], "product_ids": state["product_ids"],
        "products_overridden": True, "person_source": state["person_source"], "contact_id": state["contact_id"],
        "name": state["name"], "email": state["email"], "phone": state["phone"],
        "due_date": state["due_date"] or None, "due_manual": True,
        "status": {"draft": "in_progress", "review": "in_review", "approved": "approved", "closed": "completed"}[phase],
        "responsible": person_name(owner), "request_type": "medical_question", "direction": "incoming",
        "result": "Response provided" if phase == "closed" else ""}
    route.details = details
    linked = {link.attachment_id for link in route.document_links if not link.is_deleted}
    needed = {identifier for group in state["files"].values() for identifier in group}
    # Retain old links: a snapshot may still refer to a removed draft attachment.
    for identifier in needed - linked:
        db.add(SafetyReportRouteDocument(route_id=route.id, attachment_id=identifier))
    log_audit(db, entity_type="SafetyReportRoute", entity_id=route.id, action="medical_" + action,
              old_value=old, new_value=details, user_id=actor.id, source_module="Medical requests")
    db.commit()


def change(db, identifier, action, form, actor, permissions):
    lock_snapshot_inputs(db, ("SafetyReport", "SafetyReportRoute", "SafetyReportRouteDocument", "Attachment",
                              "DocumentVersion", "ContractContact", "Product", "User"))
    route = get_route(db, identifier)
    try:
        expected = int(form.get("expected_version", ""))
        expected_report = int(form.get("expected_report_version", ""))
    except (ValueError, TypeError):
        raise HTTPException(422, "Reload the medical request before saving.")
    require_version(route, expected)
    require_version(route.report, expected_report)
    state = state_for(route)
    phase = state["phase"]
    if phase == "closed":
        raise HTTPException(409, "The medical request is completed and read-only.")
    if action not in {"save", "submit", "return", "revise", "approve", "complete"}:
        raise HTTPException(404, "Unknown medical request action.")
    required = "approve" if action == "approve" else "edit"
    if required not in permissions:
        raise HTTPException(403, "Insufficient permission for this action.")
    if action == "revise":
        if phase not in {"review", "approved"}:
            raise HTTPException(409, "The answer is already in preparation.")
        assign_state(db, route, {**state, "phase": "draft", "revision": state["revision"] + 1,
            "approved_at": "", "approved_by": "", "submitted_at": "", "review_notes": ""}, actor, action)
        return route
    if action == "return" and phase != "review" or action == "approve" and phase != "review" or action == "submit" and phase != "draft" or action == "complete" and phase != "approved":
        raise HTTPException(409, "The request stage has changed. Refresh the card.")
    if action == "save" and form.get("form_phase") != phase:
        raise HTTPException(409, "This form belongs to another request stage.")

    if phase == "draft":
        for key in ("question", "draft", "references"):
            state[key] = text(form, key, 100000) or ""
        state["product_ids"] = crud.validate_message_product_ids(db, form.getlist("product_ids"))
        state["owner_id"] = text(form, "owner_id", 36) or ""
        require_user(db, state["owner_id"])
        state["due_date"] = optional_date(text(form, "due_date", 10))
        source = text(form, "person_source", 20) or "sender"
        if source not in {"sender", "reporter", "manual"}:
            raise ValueError("Choose the source of contact details.")
        contact_id = text(form, "contact_id", 36) if source == "manual" else getattr(route.report, source + "_contact_id")
        values = {"partner_id": route.report.partner_id, "sender_contact_id": contact_id,
                  **{"sender_" + key: text(form, key, 255) for key in ("name", "email", "phone")}}
        if flag(form, "save_contact") and not {"create", "manage_reference_data"} & permissions:
            raise HTTPException(403, "Creating a directory contact requires additional permission.")
        prepare_message_contacts(db, values, save_sender=flag(form, "save_contact"),
                                 allow_duplicate=False, existing_report=route.report)
        state.update(person_source=source, contact_id=values.get("sender_contact_id"))
        state.update({key: values.get("sender_" + key) or "" for key in ("name", "email", "phone")})
        save_files(db, route, state, form, actor.id, permissions, ("question", "answer"))
        if action == "submit":
            if not state["question"]:
                raise ValueError("Enter the exact question.")
            if not state["draft"] and not state["files"]["answer"]:
                raise ValueError("Enter an answer or attach an answer file.")
            state["phase"] = "review"
            state["submitted_at"] = utcnow().isoformat()
            products = [db.get(Product, key) for key in state["product_ids"]]
            state["versions"].append({"number": state["revision"], "text": state["draft"],
                "question": state["question"], "references": state["references"],
                "product_ids": list(state["product_ids"]), "products": [p.product_name for p in products],
                "contact": {key: state[key] for key in ("contact_id", "name", "email", "phone")},
                "submitted_at": state["submitted_at"], "submitted_by": actor.id,
                "files": {group: file_records(db, route, state["files"][group], require_file=group == "answer")
                          for group in ("question", "answer")}})
            state.update(approved_at="", approved_by="", review_notes="")
    elif phase == "review":
        state["reviewer_id"] = text(form, "reviewer_id", 36) or ""
        reviewer = require_user(db, state["reviewer_id"], approval=True)
        state["review_notes"] = text(form, "review_notes", 10000) or ""
        if action == "return":
            if not state["review_notes"]:
                raise ValueError("Enter the revision comments.")
            # Save the reason against the frozen version before opening the next one.
            state["versions"][-1]["returned"] = {"at": utcnow().isoformat(), "by": actor.id,
                                                       "comment": state["review_notes"]}
            state["phase"] = "draft"
            state["revision"] += 1
            state["submitted_at"] = ""
        elif action == "approve":
            if reviewer is not None and reviewer.id != actor.id:
                raise HTTPException(403, "An approval can only be recorded by the selected reviewer.")
            state.update(phase="approved", reviewer_id=actor.id, approved_by=actor.id, approved_at=utcnow().isoformat())
            state["versions"][-1]["approval"] = {"at": state["approved_at"], "by": actor.id,
                "name": person_name(actor), "comment": state["review_notes"]}
            state.update(recipient=state["recipient"] or state["name"],
                         destination=state["destination"] or state["email"])
    elif phase == "approved":
        state["channel"] = text(form, "channel", 30) or "email"
        if state["channel"] not in CHANNELS:
            raise ValueError("Choose a response channel.")
        for key, maximum in (("recipient", 255), ("destination", 1000), ("send_note", 10000)):
            state[key] = text(form, key, maximum) or ""
        state["sent_date"] = optional_date(text(form, "sent_date", 10))
        save_files(db, route, state, form, actor.id, permissions, ("proof",))
        if action == "complete":
            if not state["recipient"] or not state["destination"] or not state["sent_date"]:
                raise ValueError("Enter the recipient, contact or address and actual response date.")
            received = route.report.received_date or route.report.received_at.date()
            if date.fromisoformat(state["sent_date"]) < received:
                raise ValueError("The response date cannot precede receipt of the request.")
            from app.config import get_settings
            from zoneinfo import ZoneInfo
            if date.fromisoformat(state["sent_date"]) > datetime.now(ZoneInfo(get_settings().business_timezone)).date():
                raise ValueError("An actual response date cannot be in the future.")
            if state["channel"] == "email":
                from email.headerregistry import Address
                from email.errors import HeaderParseError
                try:
                    address = Address(addr_spec=state["destination"])
                    if not address.username or not address.domain:
                        raise ValueError("Incomplete address")
                except (ValueError, HeaderParseError):
                    raise ValueError("Check the recipient email address.")
            if state["channel"] == "phone" and not state["send_note"]:
                raise ValueError("Record the telephone response.")
            state.update(phase="closed", completed_at=utcnow().isoformat())
            state["response"] = {"at": state["completed_at"], "by": actor.id, "revision": state["revision"],
                "recipient": state["recipient"], "channel": state["channel"], "destination": state["destination"],
                "date": state["sent_date"], "comment": state["send_note"],
                "proof": file_records(db, route, state["files"]["proof"])}
    assign_state(db, route, state, actor, action)
    return route
