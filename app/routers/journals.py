from dataclasses import replace
from urllib.parse import urlencode

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app import crud
from app.auth import require_permission
from app.database import get_db
from app.message_journal import JournalFilters, ROUTE_LABELS, SECTIONS, export_journal, journal_entries, journal_filters
from app.pagination import paginate_items
from app.templating import templates
from app.journal_navigation import JOURNALS, QUALITY_TOPICS
from app.routers.reconciliation_journal import router as reconciliation_journal_router
from app.journal_workbook import (CARD_LABELS, CHANNEL_LABELS, PRESETS, REQUEST_TYPES,
                                  export_workspace, selected_cards, workbook_sheets, workspace_rows)


router = APIRouter()
router.include_router(reconciliation_journal_router)


@router.get("/message-journal", response_class=HTMLResponse)
@router.get("/quality-complaints", response_class=HTMLResponse)
@router.get("/medical-requests", response_class=HTMLResponse)
@router.get("/other-messages", response_class=HTMLResponse)
def message_journal_page(request: Request, filters: JournalFilters = Depends(journal_filters),
                         page: int = 1, per_page: int | None = None, db: Session = Depends(get_db)):
    section = SECTIONS.get(request.url.path)
    if section:
        filters = replace(filters, route_kind=section[0], preset="")
    matching = journal_entries(db, filters)
    entries, pagination = paginate_items(matching, page, per_page)
    rows, row_pagination = paginate_items(workspace_rows(matching, filters), page, per_page)
    if section and section[0] == "medical":
        medical_rows = [(entry, card) for entry in matching for card in entry.cards
                        if card.kind == "medical" and card.request_type not in {"followup", "regulatory"}]
        # Keep explicitly classified legacy sources visible until a route is created.
        medical_rows.extend((entry, None) for entry in matching if not entry.cards)
        rows, row_pagination = paginate_items(medical_rows, page, per_page)
        pagination = row_pagination
    if section and section[0] == "quality":
        quality_rows = [(entry, card) for entry in matching for card in entry.cards if card.kind == "quality"]
        quality_rows.extend((entry, None) for entry in matching if not entry.cards)
        rows, row_pagination = paginate_items(quality_rows, page, per_page)
        pagination = row_pagination
    scenarios = []
    for preset, label in PRESETS:
        scenario = replace(filters, preset=preset, route_kind=preset if preset in ROUTE_LABELS else "", status_filter="",
                           channel="", request_type=filters.request_type if preset == "medical" else "")
        scenarios.append((preset, label, "/message-journal?" + urlencode(scenario.params())))
    sheets = workbook_sheets(matching, filters, request.state.lang)
    return templates.TemplateResponse(request, "message_work_queue.html" if section else "message_journal.html", {
        "request": request, "entries": entries, "pagination": pagination, "filters": filters,
        "section": section, "route_labels": ROUTE_LABELS,
        "page_title": section[2] if section else JOURNALS[0][1],
        "active_page": section[1] if section else "message_journal",
        "partners": crud.list_partners(db), "products": crud.list_products(db),
        "journal_export_url": filters.export_url(),
        "journal_filter_form": True,
        "scenarios": scenarios,
        "selected_preset": filters.preset or filters.route_kind or "incoming",
        "journal_navigation": JOURNALS, "journal_key": "messages",
        "display_rows": rows, "row_pagination": row_pagination,
        "incoming_count": len(matching), "card_count": sum(len(selected_cards(entry, filters)) for entry in matching),
        "unlinked_count": sum(not selected_cards(entry, filters) for entry in matching) if filters.route_kind else 0,
        "card_labels": CARD_LABELS, "channel_labels": CHANNEL_LABELS, "request_types": REQUEST_TYPES,
        "channel_options": sorted(({"email", "hotline", filters.channel} | {entry.channel for entry in matching}) - {""}),
        "status_options": sorted({"new", "not_started", "in_progress", "triaged", "case_created", "completed", "closed"}
                                 | {card.status for entry in matching for card in selected_cards(entry, filters)}
                                 | {entry.status for entry in matching} | ({filters.status_filter} if filters.status_filter else set())),
        "export_sheets": [(name, sheet_rows[0], len(sheet_rows) - 1) for name, sheet_rows in sheets],
        "new_message_url": "/safety-reports/new" + (f"?route_kind={section[0]}" if section else ""),
    })


@router.get("/journals/{journal_key}", response_class=HTMLResponse)
def journal_placeholder(request: Request, journal_key: str,
                        topic: Literal["icsr", "audits", "capa", "documents"] = "icsr"):
    journal = next((item for item in JOURNALS if item[0] == journal_key and journal_key != "messages"), None)
    if journal is None:
        raise HTTPException(404, "Журнал не найден.")
    return templates.TemplateResponse(request, "journal_placeholder.html", {
        "request": request, "page_title": journal[1], "active_page": journal[4],
        "journal_navigation": JOURNALS, "journal_key": journal_key,
        "quality_topics": QUALITY_TOPICS if journal_key == "quality-control" else {}, "topic": topic,
    })


def journal_download(db, filters, extension, dosage_form_language):
    return Response(export_journal(db, filters, extension=extension, dosage_form_language=dosage_form_language),
        media_type="text/csv" if extension == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=safety_message_journal.{extension}"})


@router.get("/message-journal/export.xlsx", dependencies=[Depends(require_permission("export"))])
def export_message_journal_xlsx(request: Request, filters: JournalFilters = Depends(journal_filters),
                               dosage_form_language: str = "ru", layout: Literal["classic", "workspace"] = "workspace",
                               db: Session = Depends(get_db)):
    if layout == "workspace":
        sheets = workbook_sheets(journal_entries(db, filters), filters, request.state.lang)
        return Response(export_workspace(sheets),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename=message_journal.xlsx'})
    return journal_download(db, filters, "xlsx", dosage_form_language)


@router.get("/message-journal/export.csv", dependencies=[Depends(require_permission("export"))])
def export_message_journal_csv(filters: JournalFilters = Depends(journal_filters),
                              dosage_form_language: str = "ru", db: Session = Depends(get_db)):
    return journal_download(db, filters, "csv", dosage_form_language)
