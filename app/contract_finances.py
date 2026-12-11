from datetime import date
from hashlib import sha256
import json

from sqlalchemy.orm import Session

from app import crud
from app.models import Contract


def base_contract_for_partner(db: Session, partner_id: str, contract_id: str) -> Contract | None:
    if not contract_id:
        return None
    contract = crud.get_contract(db, contract_id)
    if contract and contract.partner_id == partner_id and contract.contract_type == "pharmacovigilance_agreement":
        return contract
    return None


def current_finances(db: Session, base: Contract, effective_on: date) -> dict:
    """Apply active amendments in date order to the base contract's terms."""
    addenda = sorted(
        (
            row for row in base.additional_agreements
            if not row.is_deleted and row.is_active and row.partner_id == base.partner_id
            and row.contract_type == "additional_agreement" and row.covers_date(effective_on)
        ),
        key=lambda row: (row.contract_date, row.created_at, row.id),
    )
    terms = ""
    tariffs = {}
    for contract in (base, *addenda):
        if contract.is_financial_revision:
            terms = ""
            tariffs.clear()
        if contract.financial_terms is not None:
            terms = contract.financial_terms
        for tariff in crud.list_contract_accounting_tariffs(db, contract.id):
            if tariff.is_active:
                tariffs[tariff.service_id] = {
                    "service_id": tariff.service_id,
                    "service_name": tariff.service.name if tariff.service else tariff.service_id,
                    "unit": tariff.unit,
                    "price": tariff.price,
                    "comment": tariff.comment,
                }
            else:
                tariffs.pop(tariff.service_id, None)

    snapshot = {
        "parent_contract_id": base.id,
        "effective_on": effective_on.isoformat(),
        "terms": terms,
        "tariffs": sorted(tariffs.values(), key=lambda row: (row["service_name"].casefold(), row["service_id"])),
    }
    snapshot["token"] = sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    return snapshot
