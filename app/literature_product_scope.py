"""Resolve the current monitoring card from confirmed registration replacements."""

from collections import defaultdict
from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload, selectinload

from app.crud import registration_partner_ids
from app.literature_sources import normalized_label
from app.models import Product, ProductRegistrationCertificate, ProductSubstance


def dosage_form_key(product, stated_form=None):
    label = normalized_label(stated_form or product.dosage_form)
    if product.dosage_form_ref and (not stated_form or label in {
        normalized_label(product.dosage_form_ref.name_ru),
        normalized_label(product.dosage_form_ref.name_en),
        normalized_label(product.dosage_form),
    }):
        return normalized_label(product.dosage_form_ref.name_ru or product.dosage_form_ref.name_en)
    return label


def replacement_scope(db, day):
    successor = joinedload(ProductRegistrationCertificate.product)
    previous = joinedload(ProductRegistrationCertificate.replaces_registration).joinedload(ProductRegistrationCertificate.product)
    relations = db.scalars(select(ProductRegistrationCertificate).where(
        ProductRegistrationCertificate.replaces_registration_id.is_not(None),
        ProductRegistrationCertificate.is_deleted.is_(False),
        or_(ProductRegistrationCertificate.registration_date.is_(None), ProductRegistrationCertificate.registration_date <= day),
    ).options(
        successor.joinedload(Product.dosage_form_ref),
        successor.selectinload(Product.registration_certificates),
        successor.selectinload(Product.substance_links).joinedload(ProductSubstance.substance),
        successor.selectinload(Product.partner_registration_links),
        previous.joinedload(Product.dosage_form_ref),
        previous.selectinload(Product.partner_registration_links),
    )).all()
    components = {}
    reviews = defaultdict(list)
    for relation in sorted(relations, key=lambda row: (row.registration_date or date.min, row.created_at, row.id)):
        former = relation.replaces_registration
        if not former or former.is_deleted or relation.product.is_deleted:
            continue
        old, new = former.product, relation.product
        old_form = dosage_form_key(old, former.dosage_form)
        new_form = dosage_form_key(new, relation.dosage_form)
        old_partners = registration_partner_ids(old, former.id)
        new_partners = registration_partner_ids(new, relation.id)
        matching = old_partners & new_partners if old_form and old_form == new_form else set()
        for partner_id in (old_partners or {None}) - matching:
            reviews[partner_id, old.id].append({
                "previous": former.registration_number, "current": relation.registration_number,
                "url": f"/products/{new.id}#registration-{relation.id}",
            })
        if new.id == old.id:
            continue
        when = (relation.registration_date or date.min, relation.created_at, relation.id)
        for partner_id in matching:
            old_component, new_component = (components.get((partner_id, product.id)) for product in (old, new))
            members = {old.id, new.id}
            existing = [value for value in (old_component, new_component) if value]
            for component in existing:
                members.update(component["members"])
            start = min(existing, key=lambda value: value["first"], default=None)
            resolved = {
                "anchor": start["anchor"] if start else old, "first": start["first"] if start else when,
                "current": new, "members": members,
            }
            for product_id in members:
                components[partner_id, product_id] = resolved
    return components, reviews


def group_product_scope(entries):
    positions = defaultdict(list)
    for row_key, row in entries.items():
        positions[row["position"]].append((row_key, row))
    grouped = {}
    for members in positions.values():
        forms = defaultdict(list)
        split = any(row["separate_forms"] for _, row in members)
        for row_key, row in members:
            forms[row["form_key"] if split else ""].append((row_key, row))
        show_forms = len(forms) > 1
        for rows_for_form in forms.values():
            row_key, primary = min(rows_for_form, key=lambda item: item[0])
            combined = {**primary}
            for field in ("substances", "strategies"):
                combined[field] = {key: value for _, row in rows_for_form for key, value in row[field].items()}
            for field in ("registrations", "forms"):
                combined[field] = sorted({value for _, row in rows_for_form for value in row[field]})
            combined["review"] = list({item["url"]: item for _, row in rows_for_form for item in row["review"]}.values())
            combined["form_separated"] = show_forms or (split and bool(combined["form_key"]))
            grouped[row_key] = combined
    return grouped
