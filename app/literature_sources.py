import hashlib
import unicodedata
from urllib.parse import urlsplit

from sqlalchemy import select

from app.models import LiteratureSource


SOURCE_CATEGORIES = {
    "regulatory": ("Сайты регуляторных органов", "Regulatory authority websites"),
    "literature": ("Научно-медицинская литература и другие открытые источники", "Scientific literature and other public sources"),
}


def normalized_label(value):
    return unicodedata.normalize("NFKC", " ".join((value or "").split())).casefold()


def source_key(name):
    return hashlib.sha256(normalized_label(name).encode()).hexdigest()


def list_sources(db):
    return list(db.scalars(select(LiteratureSource).where(
        LiteratureSource.is_deleted.is_(False),
    ).order_by(LiteratureSource.category.desc(), LiteratureSource.name)))


def validate_source_url(value):
    value = value.strip()
    if value:
        address = urlsplit(value)
        if address.scheme not in {"https", "http"} or not address.hostname or address.username is not None:
            raise ValueError("Укажите ссылку на источник с http:// или https://.")
    return value or None
