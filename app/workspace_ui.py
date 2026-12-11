from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from sqlalchemy import select
from starlette.datastructures import UploadFile

from app import crud
from app.audit import log_audit
from app.models import Attachment, Partner
from app.routers.placeholders import store_document_file
from app.templating import templates


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"
    required: bool = False
    choices: tuple = ()
    limit: int = 255
    partners: tuple[Partner, ...] | None = None


def ref(name, label, options, required=False):
    return Field(name, label, "select", required, tuple(options))


def partner_ref(label, partners):
    partners = tuple(partners)
    choices = tuple((partner.id, partner.partner_name) for partner in partners)
    return Field("partner_id", label, "select", choices=choices, partners=partners)


def rows(db, model, *rules):
    return db.scalars(
        select(model).where(model.is_deleted.is_(False), *rules)
        .order_by(model.created_at.desc(), model.id)
    ).all()


def record(db, model, record_id):
    row = db.get(model, record_id) if record_id else None
    if row is None or row.is_deleted:
        raise HTTPException(404, "Запись не найдена.")
    return row


async def posted(request: Request):
    return await request.form()


def expected_version(form):
    try:
        version = int(form.get("expected_version", ""))
        if version > 0:
            return version
    except (TypeError, ValueError):
        pass
    raise HTTPException(422, "Версия записи отсутствует. Обновите страницу.")


def inputs(form, fields):
    data = {}
    for field in fields:
        raw = form.get(field.name)
        if field.kind == "file":
            if isinstance(raw, UploadFile) and raw.filename:
                data[field.name] = raw
            elif field.required:
                raise ValueError(f"Добавьте файл «{field.label}».")
            continue
        value = raw.strip() if isinstance(raw, str) else ""
        if not value:
            if field.required:
                raise ValueError(f"Заполните поле «{field.label}».")
            data[field.name] = None
            continue
        if field.kind == "select" and value not in dict(field.choices):
            raise ValueError(f"Проверьте значение поля «{field.label}».")
        if field.kind == "date":
            try:
                data[field.name] = date.fromisoformat(value)
            except ValueError:
                raise ValueError(f"Укажите дату в поле «{field.label}».") from None
            continue
        if field.kind == "url" and (urlsplit(value).scheme not in {"http", "https"} or not urlsplit(value).hostname):
            raise ValueError(f"Укажите ссылку HTTP или HTTPS в поле «{field.label}».")
        if len(value) > field.limit:
            raise ValueError(f"Поле «{field.label}» допускает до {field.limit} символов.")
        data[field.name] = value
    return data


def audit(db, request, row, action, *, old=None, new=None, field=None):
    log_audit(db, entity_type=type(row).__name__, entity_id=row.id, action=action,
              user_id=request.state.current_user.id, field_name=field, old_value=old, new_value=new)


def save(db, request, row, values, fields=(), module=""):
    creating = row.id is None
    file_names = {field.name for field in fields if field.kind == "file"}
    old = {key: getattr(row, key) for key in values if key not in file_names}
    for key, value in values.items():
        if key not in file_names:
            setattr(row, key, value)
    db.add(row)
    db.flush()
    for key in file_names & values.keys():
        setattr(row, key, save_file(db, request, row, values[key], module))
    for key in values:
        if creating or old.get(key) != getattr(row, key):
            audit(db, request, row, "CREATE" if creating else "UPDATE", field=key,
                  old=old.get(key), new=getattr(row, key))
    return row


def save_file(db, request, row, upload, module, *, title=None):
    stored = store_document_file(upload)
    attachment = crud.create_attachment(
        db, file_name=upload.filename, attachment_type=module,
        document_title=title or getattr(row, "title", upload.filename), document_type=module,
        related_object_type=type(row).__name__, related_object_id=row.id,
        mime_type=upload.content_type, file_size_bytes=stored["file_size_bytes"],
        storage_path=stored["storage_path"], checksum_sha256=stored["checksum_sha256"],
        uploaded_by_user_id=request.state.current_user.id, commit=False,
    )
    return attachment.id


def file_link(db, file_id):
    attachment = db.get(Attachment, file_id) if file_id else None
    if attachment is None or attachment.is_deleted:
        return None
    return (attachment.file_name, f"/documents/{attachment.id}/download")


def option_lists(db):
    partners = crud.list_partners(db)
    return {
        "partners": [(row.id, row.partner_name) for row in partners],
        "partner_records": partners,
        "products": [(row.id, row.product_name) for row in crud.list_products(db)],
        "people": [(row.id, row.full_name or row.login or row.email) for row in crud.list_users(db)],
    }


def values_for(row, fields):
    return {field.name: getattr(row, field.name, None) for field in fields}


def form_card(db, action, groups, *, row=None, values=None, readonly=False, **options):
    fields = [field for _, group in groups for field in group]
    return {
        "action": action, "groups": groups, "readonly": readonly,
        "values": values_for(row, fields) | (values or {}),
        "files": {field.name: file_link(db, getattr(row, field.name, None))
                  for field in fields if field.kind == "file"},
        **options,
    }


def table(title, columns, entries, *, actions=(), empty=None):
    return {"title": title, "columns": columns, "entries": entries, "actions": actions, "empty": empty}


def view(request, title, active_page, *, template="workflow.html", **context):
    return templates.TemplateResponse(request, template, {
        "page_title": title, "active_page": active_page,
        **{key: request.query_params.get(key) for key in ("message", "validation", "error")},
        **context,
    })
