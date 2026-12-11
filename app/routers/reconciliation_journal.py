from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app import crud
from app.auth import require_permission
from app.database import get_db
from app.journal_navigation import JOURNALS
from app.pagination import paginate_query
from app.reconciliation_journal import (
    STATUS_LABELS, ReconciliationJournalFilters, export_reconciliation_journal,
    local_confirmation, reconciliation_journal_filters, reconciliation_journal_query,
)
from app.templating import templates


router = APIRouter()


@router.get("/journals/reconciliation", response_class=HTMLResponse)
def reconciliation_journal_page(
    request: Request, filters: ReconciliationJournalFilters = Depends(reconciliation_journal_filters),
    page: int = 1, per_page: int | None = None, db: Session = Depends(get_db),
):
    records, pagination = paginate_query(reconciliation_journal_query(db, filters), page, per_page)
    return templates.TemplateResponse(request, "reconciliation_journal.html", {
        "request": request, "page_title": "Журналы сверки", "active_page": "journal_reconciliation",
        "journal_navigation": JOURNALS, "journal_key": "reconciliation",
        "records": records, "pagination": pagination, "filters": filters,
        "partners": crud.list_partners(db), "status_labels": STATUS_LABELS,
        "local_confirmation": local_confirmation,
    })


@router.get("/journals/reconciliation/export.xlsx", dependencies=[Depends(require_permission("export"))])
def reconciliation_journal_excel(
    filters: ReconciliationJournalFilters = Depends(reconciliation_journal_filters), db: Session = Depends(get_db),
):
    records = reconciliation_journal_query(db, filters).all()
    partner = crud.get_partner(db, filters.partner_id) if filters.partner_id else None
    content = export_reconciliation_journal(records, filters, partner.partner_name if partner else "")
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="reconciliation_journal.xlsx"',
                             "Cache-Control": "no-store"})
