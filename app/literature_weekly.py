"""Source-first weekly literature decisions and their strategy composition."""

import hashlib
import json
from datetime import date, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.audit import log_audit
from app.case_numbering import business_timezone
from app.literature_product_scope import dosage_form_key, group_product_scope, replacement_scope
from app.literature_sources import normalized_label, source_key
from app.models import LiteratureMonitoringPlan as Plan, LiteratureMonitoringPlanProduct as PlanProduct
from app.models import LiteratureWeeklySource, Product, ProductSubstance
from app.workflow_models import MonitoringStrategyRevision


BASE = "/literature-monitoring"
WEEK_INPUTS = (
    "LiteratureWeeklySource", "LiteratureMonitoringPlan", "LiteratureMonitoringPlanProduct",
    "Partner", "Product", "ProductRegistrationCertificate", "ProductSubstance", "Substance",
)


def current_day():
    return datetime.now(business_timezone()).date()


def monday(day):
    return day - timedelta(days=day.weekday())


def sunday(start):
    return start + timedelta(days=min(6, (date.max - start).days))


def week_url(week, *, view="sources", group="partner", partner_id="", notice=""):
    params = {"tab": "weekly", "week": week.isoformat()}
    if view == "journals":
        params["view"] = view
        if partner_id:
            params["journal_partner"] = partner_id
    elif group == "inn":
        params["group"] = group
    if notice:
        params["notice"] = notice
    return f"{BASE}?{urlencode(params)}"


def normalized_sources(text):
    for line in text.splitlines():
        name = " ".join(line.split())
        if name:
            yield source_key(name), name


def effective_revisions(db, plan_ids, day):
    if not plan_ids:
        return {}
    statement = select(MonitoringStrategyRevision).where(
        MonitoringStrategyRevision.plan_id.in_(plan_ids),
        MonitoringStrategyRevision.is_deleted.is_(False),
        MonitoringStrategyRevision.effective_date <= day,
    ).order_by(
        MonitoringStrategyRevision.effective_date.desc(),
        MonitoringStrategyRevision.created_at.desc(),
        MonitoringStrategyRevision.id,
    )
    revisions = {}
    for row in db.scalars(statement):
        revisions.setdefault(row.plan_id, row)
    return revisions


def registration_numbers(product):
    numbers = [ru.registration_number for ru in product.registration_certificates if not ru.is_deleted]
    return list(dict.fromkeys(number for number in numbers + [product.authorization_number] if number))


def strategy_composition(db, week, today):
    end = sunday(week)
    through = max(week, min(end, today))
    products = selectinload(Plan.products).joinedload(PlanProduct.product)
    plans = db.scalars(
        select(Plan).where(
            Plan.is_deleted.is_(False),
            Plan.status == "active",
            Plan.start_date <= through,
            or_(Plan.end_date.is_(None), Plan.end_date >= week),
        ).options(
            joinedload(Plan.partner),
            joinedload(Plan.active_substance),
            products.joinedload(Product.dosage_form_ref),
            products.selectinload(Product.registration_certificates),
            products.selectinload(Product.substance_links).joinedload(ProductSubstance.substance),
        ).order_by(Plan.start_date.desc(), Plan.id)
    ).all()
    revisions = effective_revisions(db, [plan.id for plan in plans], through)
    projections, reviews = replacement_scope(db, through) if plans else ({}, {})
    sources = {}
    for plan in plans:
        if plan.partner.is_deleted:
            continue
        revision = revisions.get(plan.id)
        strategy = {
            "id": plan.id,
            "label": f"{revision.title} · {revision.label}" if revision else "",
            "url": f"{BASE}/strategies/{plan.id}" + (f"?revision_id={revision.id}" if revision else ""),
        }
        source_names = dict(normalized_sources(plan.monitoring_sources))
        for link in plan.products:
            if link.is_deleted or not link.product:
                continue
            projection = projections.get((plan.partner_id, link.product_id))
            anchor, product = (projection["anchor"], projection["current"]) if projection else (link.product, link.product)
            if product.is_deleted:
                continue
            members = projection["members"] if projection else {link.product_id}
            review = [notice for item in sorted(members) for partner_id in (plan.partner_id, None)
                      for notice in reviews.get((partner_id, item), ())]
            if plan.active_substance and not plan.active_substance.is_deleted:
                substances = {plan.active_substance.id: plan.active_substance.substance_name}
            else:
                substances = {
                    item.substance_id: item.substance.substance_name
                    for item in product.substance_links
                    if not item.is_deleted and item.substance and not item.substance.is_deleted
                    and item.substance_role == "active"
                }
            row_key = f"{plan.partner_id}:{anchor.id}"
            form = product.dosage_form_name()
            position = f"{plan.partner_id}:{normalized_label(anchor.product_name)}"
            for key, name in source_names.items():
                source = sources.setdefault(key, {"name": name, "entries": {}})
                row = source["entries"].setdefault(row_key, {
                    "partner_id": plan.partner_id, "partner": plan.partner.partner_name,
                    "product_id": product.id, "product": product.product_name,
                    "form": form, "forms": [form] if form else [], "strength": product.strength,
                    "form_key": dosage_form_key(product), "position": position, "review": review,
                    "separate_forms": False,
                    "registrations": registration_numbers(product), "substances": {}, "strategies": {},
                })
                row["substances"].update(substances)
                row["strategies"][plan.id] = strategy
                row["separate_forms"] |= plan.separate_forms
    for source in sources.values():
        source["entries"] = group_product_scope(source["entries"])
    return sources


def load_week(db, week, today):
    saved = {
        row.source_key: row for row in db.scalars(select(LiteratureWeeklySource).where(
            LiteratureWeeklySource.week_start == week,
        ))
    }
    configured = strategy_composition(db, week, today)
    week_is_past = week < monday(today)
    sources = {}
    for key in configured.keys() | saved.keys():
        record = saved.get(key)
        if record and week_is_past:
            name, active = record.name, record.composition
        else:
            source = configured.get(key)
            name, active = (source["name"], source["entries"]) if source else (record.name, {})
        outcomes = record.outcomes if record else {}
        remembered = {
            row_key: record.composition[row_key]
            for row_key in outcomes
            if row_key not in active
        }
        digest = hashlib.sha256(json.dumps(
            [key, week.isoformat(), record.version if record else 0, name, active],
            sort_keys=True, ensure_ascii=False,
        ).encode()).hexdigest()
        if active or remembered or (record and record.last_action):
            sources[key] = {
                "key": key, "name": name, "active": active, "entries": {**remembered, **active},
                "outcomes": outcomes, "record": record, "token": digest,
            }
    return dict(sorted(sources.items(), key=lambda item: (item[1]["name"].casefold(), item[0])))


def relevant_entries(source, inn):
    return {key: row for key, row in source["active"].items() if not inn or inn in row["substances"]}


def publication_url(row):
    params = {
        "tab": "results", "partner_id": row["partner_id"], "product_id": row["product_id"],
        "plan_id": next(iter(row["strategies"]), ""), "from_weekly": "1",
    }
    return f"{BASE}?{urlencode(params)}"


def apply_decision(db, source, week, actor_id, action, scope, inn, selected, replace):
    current = source["outcomes"]
    record = source["record"]
    if action == "undo":
        previous = record.last_action if record else None
        if not previous or previous["id"] != scope or previous["actor_id"] != actor_id:
            raise StaleDataError("This decision can no longer be undone.")
        changed = previous["before"]
        before = {key: current.get(key) for key in changed}
        notice = None
        audit_scope = {"undone": previous["id"]}
    else:
        if action == "source_no":
            eligible = relevant_entries(source, "")
        elif action in {"search_no", "search_yes"}:
            eligible = relevant_entries(source, inn)
        else:
            eligible = relevant_entries(source, "")

        if action in {"row_yes", "row_no"}:
            keys = selected if len(selected) == 1 else []
        elif action == "search_yes":
            keys = list(eligible) if scope == "all" else selected if scope == "selected" else []
        else:
            keys = list(eligible)
        if not keys or not set(keys).issubset(eligible):
            raise ValueError("Select products within the current search.")
        result = "yes" if action in {"search_yes", "row_yes"} else "no"
        changed = {key: result for key in keys if current.get(key) != result}
        before = {key: current.get(key) for key in changed}
        if any(before.values()) and not replace:
            raise ValueError("Confirm replacement of the earlier decision.")
        notice = uuid4().hex if changed else None
        audit_scope = {"inn": inn if action.startswith("search_") else "", "mode": scope}

    if not changed:
        return None

    if record is None:
        record = LiteratureWeeklySource(week_start=week, source_key=source["key"])
        db.add(record)
    record.name = source["name"]
    record.composition = source["entries"]
    record.outcomes = {key: value for key, value in (current | changed).items() if value is not None}
    record.last_action = {"id": notice, "actor_id": actor_id, "before": before} if notice else None
    db.flush()
    log_audit(
        db, entity_type="LiteratureWeeklySource", entity_id=record.id, action="update",
        field_name="outcomes", user_id=actor_id, source_module="Literature Monitoring",
        old_value=json.dumps(before, ensure_ascii=False),
        new_value=json.dumps(changed, ensure_ascii=False),
        comment=json.dumps({
            "week": week.isoformat(), "source": source["name"], "decision": action,
            "operation": notice, **audit_scope,
        }, ensure_ascii=False),
    )
    return notice
