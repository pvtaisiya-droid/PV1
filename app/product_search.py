import re

from app.i18n import translate
from app.models import Product
from app.product_register import build_product_register, card_registrations, normalized_text


# Published spellings that differ from mechanical transliteration.
# https://ismigen.ru/ and https://www.panaceabiotec.com/en/our-products
TRADE_NAME_ALIASES = {
    "ismigen": ("Исмиген",),
    "исмиген": ("ISMIGEN",),
    "майсепт": ("Mycept",),
    "mycept": ("Майсепт",),
    "панимун биорал": ("Panimun Bioral",),
    "panimun bioral": ("Панимун Биорал",),
}

RU_LETTERS = "абвгдежзийклмнопрстуфхцчшщъыьэюя"
LATIN_LETTERS = "a b v g d e zh z i y k l m n o p r s t u f kh ts ch sh shch - y - e yu ya".split()
TO_LATIN = str.maketrans(dict(zip(RU_LETTERS, LATIN_LETTERS, strict=True)) | {"ъ": "", "ь": ""})
TO_CYRILLIC = dict(zip(LATIN_LETTERS, RU_LETTERS, strict=True)) | {
    "e": "е", "y": "й", "c": "к", "h": "х", "j": "дж", "q": "к", "w": "в", "x": "кс",
}
TO_CYRILLIC.pop("-")
LATIN_SEQUENCE = re.compile("|".join(sorted(TO_CYRILLIC, key=len, reverse=True)))


def product_search_names(product: Product) -> list[str]:
    names = [product.product_name, product.product_name_normalized, product.product_name_en]
    names.extend(entry["name"] for entry in product.foreign_trade_names or [])
    for name in tuple(names):
        key = normalized_text(name).rstrip(" ®")
        names.extend(TRADE_NAME_ALIASES.get(key, ()))
        if re.search(r"[а-я]", key):
            names.append(key.translate(TO_LATIN))
        if re.search(r"[a-z]", key):
            names.append(LATIN_SEQUENCE.sub(lambda match: TO_CYRILLIC[match[0]], key))

    for link in product.substance_links:
        if not link.is_deleted and link.substance and not link.substance.is_deleted:
            names.extend((link.substance.substance_name, link.substance.inn_name))
    return list(dict.fromkeys(normalized_text(name) for name in names if name))


def picker_card_label(product: Product) -> str:
    strength = " ".join((product.strength or "").split())
    strength = re.sub(r"(?<=\d)(?=[A-Za-zА-Яа-я])", " ", strength)
    return f"{product.product_name} — {strength}" if strength else product.product_name


def medicine_picker_catalog(products: list[Product], language: str) -> dict:
    catalog = {}
    for row in build_product_register(products):
        group_id = row.products[0].id
        preferred_id = row.preferred_product_id
        for product in row.products:
            catalog[product.id] = {
                "group": group_id,
                "preferred": preferred_id,
                "label": picker_card_label(product),
                "names": product_search_names(product),
                "partner": product.mah_partner.partner_name if product.mah_partner else "",
                "form": product.dosage_form_name(language),
                "registrations": [
                    {
                        "number": entry.number,
                        "status": translate(entry.status, language),
                        "active": entry.status == "registration_active",
                        "country": entry.country,
                    }
                    for entry in card_registrations(product)
                ],
            }
    return catalog
