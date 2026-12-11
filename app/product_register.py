import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from app import crud
from app.models import Product


PRODUCT_STATUS_ALIASES = {
    "authorized": "registration_active",
    "active": "registration_active",
    "archive": "archived",
}


def normalize_product_status(value: str | None) -> str | None:
    status = (value or "").strip()
    return PRODUCT_STATUS_ALIASES.get(status, status) or None


def normalized_text(value: str | None) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(text.split())


@dataclass(frozen=True)
class Registration:
    number: str
    country: str
    status: str | None

    @property
    def key(self) -> tuple[str, str]:
        number = re.sub(r"\s+", "", normalized_text(self.number))
        return self.country, re.sub(r"[‐‑‒–—−]", "-", number)


@dataclass(frozen=True)
class RegisterRegistration:
    number: str
    country: str
    statuses: tuple[str, ...]
    product: Product
    repeated: bool
    status_conflict: bool


@dataclass(frozen=True)
class RegisterRow:
    products: list[Product]
    registrations: list[RegisterRegistration]

    @property
    def preferred_product_id(self) -> str | None:
        if len(self.products) < 2 or any(row.status_conflict for row in self.registrations):
            return None
        current = []
        for product in self.products:
            statuses = {entry.status for entry in card_registrations(product)}
            if "registration_active" in statuses and product.is_active:
                current.append(product.id)
            elif not statuses or not statuses <= {"inactive", "archived", "cancelled", "replaced"}:
                return None
        return current[0] if len(current) == 1 else None


def card_registrations(product: Product) -> list[Registration]:
    certificates = crud.product_registration_certificates(product)
    if certificates:
        entries = [(row.registration_number, row.country_code, row.status) for row in certificates]
    else:
        entries = [(product.authorization_number, None, product.authorization_status)]
    return [
        Registration(number.strip(), (country or product.authorization_country_code or "").strip().upper(),
                     normalize_product_status(status))
        for number, country, status in entries
        if normalized_text(number) not in {"", "нет ру", "без ру", "не указано", "-", "—", "n/a"}
    ]


def normalized_strength(value: str | None) -> str:
    strength = re.sub(r"(?<=\d),(?=\d)", ".", normalized_text(value))
    return re.sub(r"\s*([+,;/])\s*|(?<=\d) (?=[a-zа-я%])", r"\1", strength)


def product_group_key(product: Product) -> tuple:
    substances = frozenset(
        (link.substance_id, normalized_strength(link.strength_value), normalized_text(link.strength_unit))
        for link in product.substance_links
        if not link.is_deleted and link.substance and not link.substance.is_deleted
    )
    name = normalized_text(product.product_name).rstrip(" ®")
    form = normalized_text(product.dosage_form_name_ru).rstrip(",")
    strength = normalized_strength(product.strength)
    partner_ids = crud.product_partner_ids(product)
    if not (product.mah_partner_id in partner_ids and name and form and strength and substances):
        return (product.id,)
    return (
        product.mah_partner_id, name, form, strength, substances,
        normalized_text(product.route), frozenset(partner_ids),
    )


def build_product_register(products: list[Product]) -> list[RegisterRow]:
    groups = defaultdict(list)
    registrations_by_card = {}
    cards_by_registration = defaultdict(set)
    statuses_by_registration = defaultdict(set)
    for product in products:
        entries = card_registrations(product)
        registrations_by_card[product.id] = entries
        groups[product_group_key(product) if entries else (product.id,)].append(product)
        for entry in entries:
            cards_by_registration[entry.key].add(product.id)
            if entry.status:
                statuses_by_registration[entry.key].add(entry.status)

    rows = []
    for cards in groups.values():
        cards.sort(key=lambda product: (
            any(entry.status == "registration_active" for entry in registrations_by_card[product.id]),
            product.created_at, product.product_code,
        ), reverse=True)
        entries_by_key = defaultdict(list)
        for product in cards:
            for entry in registrations_by_card[product.id]:
                entries_by_key[entry.key].append((entry, product))

        registrations = []
        for key, entries in entries_by_key.items():
            entry, product = entries[0]
            statuses = tuple(dict.fromkeys(item.status for item, _ in entries if item.status))
            registrations.append(RegisterRegistration(
                number=entry.number,
                country=entry.country,
                statuses=statuses,
                product=product,
                repeated=len(cards_by_registration[key]) > 1,
                status_conflict=len(statuses_by_registration[key]) > 1,
            ))
        registrations.sort(key=lambda row: "registration_active" not in row.statuses)
        rows.append(RegisterRow(cards, registrations))
    return rows
