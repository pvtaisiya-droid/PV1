"""Build screening candidates from the structured evidence in PV1 cases."""
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import and_, func, or_, select

from app.duplicates import normalized_text
from app.models import Case, CaseProduct, Product, Reaction, SafetyReport


EXCLUDED_STATUSES = ("invalid", "non_safety", "cancelled", "duplicate", "nullified")


@dataclass
class ScreeningCase:
    id: str
    number: str
    received_date: date | None
    serious: bool


@dataclass
class SignalCandidate:
    product_name: str
    product_id: str | None
    reaction_name: str
    pt_code: str
    cases: dict[str, ScreeningCase] = field(default_factory=dict)

    @property
    def serious_count(self) -> int:
        return sum(case.serious for case in self.cases.values())

    @property
    def ordered_cases(self) -> list[ScreeningCase]:
        return sorted(self.cases.values(), key=lambda case: (case.received_date or date.min, case.number), reverse=True)


def signal_candidates(db, *, case_threshold=2, date_from=None, date_to=None, partner_id=None, product_id=None):
    serious = or_(Reaction.is_serious, Reaction.seriousness_death, Reaction.seriousness_life_threatening,
                  Reaction.seriousness_hospitalization, Reaction.seriousness_disability,
                  Reaction.seriousness_congenital_anomaly, Reaction.seriousness_other_medically_important)
    rows = (select(Case.id.label("case_id"), Case.case_number, Case.initial_received_date,
                   CaseProduct.product_id, CaseProduct.reported_product_name, Product.product_name,
                   Reaction.meddra_pt_code, Reaction.meddra_pt_name, Reaction.reported_term, serious.label("serious"))
        .select_from(Case)
        .join(CaseProduct, CaseProduct.case_id == Case.id)
        .join(Reaction, Reaction.case_id == Case.id)
        .outerjoin(Product, Product.id == CaseProduct.product_id)
        .outerjoin(SafetyReport, SafetyReport.id == Case.safety_report_id)
        .where(Case.is_deleted.is_(False), Case.workflow_status.not_in(EXCLUDED_STATUSES),
               CaseProduct.is_deleted.is_(False), func.lower(CaseProduct.drug_role) == "suspect",
               Reaction.is_deleted.is_(False),
               or_(SafetyReport.id.is_(None), and_(SafetyReport.is_deleted.is_(False),
                                                 SafetyReport.triage_status.not_in(EXCLUDED_STATUSES))))
        .order_by(Case.initial_received_date.desc().nulls_last(), Case.id, Reaction.id, CaseProduct.id))
    if date_from is not None:
        rows = rows.where(Case.initial_received_date >= date_from)
    if date_to is not None:
        rows = rows.where(Case.initial_received_date <= date_to)
    if partner_id:
        rows = rows.where(Case.partner_id == partner_id)
    if product_id:
        rows = rows.where(CaseProduct.product_id == product_id)

    candidates: dict[tuple[str | None, str, str, str], SignalCandidate] = {}
    for row in db.execute(rows.execution_options(yield_per=500)):
        product_name = (row.product_name or row.reported_product_name or "").strip()
        pt_code = (row.meddra_pt_code or "").strip()
        reaction_name = (row.meddra_pt_name or row.reported_term or "").strip() or pt_code
        if not product_name or not reaction_name:
            continue
        # Unmapped names and uncoded terms remain separate from directory and PT matches.
        key = (row.product_id, "" if row.product_id else normalized_text(product_name),
               pt_code, "" if pt_code else normalized_text(reaction_name))
        candidate = candidates.get(key)
        if candidate is None:
            candidate = candidates[key] = SignalCandidate(product_name, row.product_id, reaction_name, pt_code)
        evidence = candidate.cases.get(row.case_id)
        if evidence is None:
            candidate.cases[row.case_id] = ScreeningCase(row.case_id, row.case_number,
                                                        row.initial_received_date, bool(row.serious))
        elif row.serious:
            evidence.serious = True

    selected = [candidate for candidate in candidates.values()
                if len(candidate.cases) >= case_threshold or candidate.serious_count]
    return sorted(selected, key=lambda item: (-item.serious_count, -len(item.cases), item.product_name.casefold(),
                                               item.reaction_name.casefold(), item.pt_code, item.product_id or ""))
