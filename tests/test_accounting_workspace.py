from datetime import date, datetime
from html import unescape
import re

from tests.test_accounting_activity_report import seed_activity_report_rows, workbook_text
from tests.test_concurrent_accounting import period_target, snapshot


def test_workspace_and_activity_export_share_partner_period_and_service_scope(client):
    seed_activity_report_rows()
    from app.database import SessionLocal
    from app.models import Partner, Case, Submission
    with SessionLocal() as db:
        selected = db.query(Partner).filter_by(partner_code="PBT").one().id
        other = Partner(partner_code="OTHER", partner_name="Чужой партнёр")
        db.add(other)
        db.flush()
        case = Case(case_number="OTHER-CASE", partner_id=other.id, initial_received_date=date(2026, 7, 1))
        db.add(case)
        db.flush()
        db.add(Submission(case_id=case.id, submission_object_type="case", submission_type="icsr",
                          recipient_type="regulator", submission_status="submitted", submitted_at=datetime(2026, 7, 20),
                          submission_number="OTHER-RECEIPT"))
        db.commit()
    params = dict(date_from="2026-07-01", date_to="2026-09-30", partner_id=selected, service="icsr")
    before = snapshot()
    page = client.get("/accounting-data", params=params)
    assert page.status_code == 200
    assert "3840835" in page.text and "OTHER-RECEIPT" not in page.text
    assert 'id="activity-psur"' not in page.text
    export = client.get("/accounting-data/activity-export", params=params)
    assert export.status_code == 200
    text = workbook_text(export.content)
    assert "3840835" in text and "OTHER-RECEIPT" not in text
    assert "Панацея Биотек" in text
    assert snapshot() == before


def test_partial_period_keeps_whole_invoice_and_export_has_same_scope(client):
    period_id, _, _, _, _ = period_target(client)
    from app import crud
    from app.database import SessionLocal
    with SessionLocal() as db:
        period = crud.get_accounting_period(db, period_id)
        other = crud.create_accounting_period(db, partner_id=period.partner_id, contract_id=period.contract_id,
                                               year=2026, quarter=2)
        other_id = other.id
    params = dict(date_from="2026-02-01", date_to="2026-02-28")
    page = client.get("/accounting-data", params=params)
    assert page.status_code == 200
    assert f'/accounting-data/{period_id}"' in page.text
    assert f'/accounting-data/{other_id}"' not in page.text
    assert "Квартал шире выбранного периода" in page.text and "20,00" in page.text
    exported = client.get("/accounting-data/export", params=params)
    assert exported.status_code == 200
    text = workbook_text(exported.content)
    assert "2026-03-31" not in text  # register exports quarter, not artificial prorated dates
    from io import BytesIO
    from zipfile import ZipFile
    from xml.etree import ElementTree as ET
    with ZipFile(BytesIO(exported.content)) as archive:
        sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    rows = sheet.findall('s:sheetData/s:row', ns)
    assert len(rows) == 2
    values = [''.join(cell.itertext()) for cell in rows[1]]
    assert values[1] == '1' and float(values[5]) == 20


def test_handoff_uses_live_lines_and_recipient_and_get_does_not_mark_sent(client):
    period_id, _, service_id, page_url, _ = period_target(client)
    from app import crud
    from app.database import SessionLocal
    from app.models import PartnerAccountingInfo
    with SessionLocal() as db:
        period = crud.get_accounting_period(db, period_id)
        deleted = crud.add_accounting_line(db, period, service_id=service_id, quantity=9, contract_price=100,
                                           product_or_inn="DELETED-LINE")
        crud.delete_accounting_line(db, deleted.id, accounting_period_id=period_id)
        db.add(PartnerAccountingInfo(partner_id=period.partner_id, legal_entity_name='ООО «Получатель <счёта>»',
                                     billing_contact_name="Анна", billing_email="billing@example.test", inn="12345"))
        db.commit()
    before = snapshot()
    page = client.get(page_url)
    assert page.status_code == 200
    handoff = unescape(re.search(r'<textarea[^>]*id="handoffText"[^>]*>(.*?)</textarea>', page.text, re.S)[1])
    assert 'ООО «Получатель <счёта>»' in handoff
    assert "DELETED-LINE" not in handoff and "Итого по строкам: 20,00" in handoff
    assert "billing@example.test" in handoff and "Черновик" in handoff
    assert "Валюта и порядок учёта НДС: уточнить по договору." in handoff
    assert snapshot() == before


def test_empty_service_selection_and_invalid_dates_show_validation(client):
    page = client.get("/accounting-data?services_selected=1")
    assert "Выберите хотя бы одну услугу" in page.text
    page = client.get("/accounting-data?date_from=bad")
    assert "Укажите корректные даты" in page.text


def test_read_only_view_hides_mutation_and_handoff_controls_and_denies_export(client):
    _, _, _, detail, _ = period_target(client)
    from app import crud
    from app.database import SessionLocal
    from app.models import Role, Permission
    with SessionLocal() as db:
        role = db.query(Role).filter_by(role_code="admin").one()
        permission = db.query(Permission).filter_by(permission_code="view").one()
        crud.update_role_permissions(db, role_id=role.id, permission_ids=[permission.id])
    page = client.get(detail)
    assert page.status_code == 200
    assert 'data-copy-handoff=' not in page.text
    assert f'action="{detail}/status"' not in page.text
    assert f'action="{detail}/lines"' not in page.text
    assert client.get(detail + '/export').status_code == 403
    page = client.get('/accounting-data')
    assert 'id="new-calculation"' not in page.text


def test_psur_owner_overrides_product_holder_and_literature_stays_with_partner(client):
    seed_activity_report_rows()
    from app.accounting_activity_report import build_activity_report
    from app.database import SessionLocal
    from app.models import Partner, PSURPlan, PSURReport, LiteratureResult
    with SessionLocal() as db:
        partner = db.query(Partner).filter_by(partner_code="PBT").one()
        other = Partner(partner_code="OTHER-HOLDER", partner_name="Другой ДРУ")
        db.add(other)
        db.flush()
        plan = db.query(PSURPlan).one()
        db.add(PSURReport(plan_id=plan.id, holder_id=other.id))
        original = db.query(LiteratureResult).one()
        db.add(LiteratureResult(plan_id=original.plan_id, partner_id=other.id,
                                publication_title="OUTSIDE-LITERATURE", publication_date=date(2026, 8, 1)))
        db.commit()
        report = build_activity_report(db, date_from=date(2026, 7, 1), date_to=date(2026, 9, 30),
                                       services=['icsr', 'psur', 'literature'], partner_id=partner.id)
        counts = {s.code: len(s.rows) for s in report.sections}
        assert counts == {'icsr': 1, 'psur': 0, 'literature': 1}
        other_report = build_activity_report(db, date_from=date(2026, 7, 1), date_to=date(2026, 9, 30),
                                             services=['psur', 'literature'], partner_id=other.id)
        assert len(other_report.sections[0].rows) == 1
        assert 'OUTSIDE-LITERATURE' in str(other_report.sections[1].rows)
