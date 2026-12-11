"""Add a source catalogue, form-specific monitoring and explicit RU replacement links."""

import hashlib
import unicodedata
from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from alembic import op


revision = "20261205_0063"
down_revision = "20261205_0062"
branch_labels = None
depends_on = None

SOURCES = (
    ("regulatory", "ГРЛС", "https://grls.rosminzdrav.ru/",
     ["Карточки РУ, ОХЛП, инструкции и листки-вкладыши", "Информационные письма по безопасности"]),
    ("regulatory", "Росздравнадзор", "https://www.roszdravnadzor.gov.ru/drugs/monitpringlp",
     ["Мониторинг эффективности и безопасности", "Контроль качества и обращения", "Письма и документы"]),
    ("regulatory", "EMA", "https://www.ema.europa.eu/",
     ["PRAC: повестки, итоги и рекомендации по сигналам", "DHPC", "Human Medicines Highlights и новости по безопасности"]),
    ("regulatory", "FDA", "https://www.fda.gov/drugs/drug-safety-and-availability/drug-safety-communications",
     ["Drug Safety Communications"]),
    ("literature", "PubMed", "https://pubmed.ncbi.nlm.nih.gov/",
     ["Поиск публикаций и переход к первичным источникам"]),
    ("literature", "eLIBRARY", "https://elibrary.ru/", []),
    ("literature", "Безопасность и риск фармакотерапии", "https://www.risksafety.ru/jour/issue/current",
     ["Текущий выпуск", "Online First"]),
    ("literature", "Отзывы об Исмигене", "https://uteka.ru/lekarstvennye-sredstva/prostuda-i-gripp/ismigen/reviews/",
     ["Лаллеманд · Исмиген"]),
)


def upgrade():
    op.add_column(
        "tblProductRegistrationCertificates",
        sa.Column("replaces_registration_id", sa.String(36), sa.ForeignKey(
            "tblProductRegistrationCertificates.id", name="fk_registration_replaces",
        )),
        inline_references=True,
    )
    op.create_index(
        "ix_tblProductRegistrationCertificates_replaces_registration_id",
        "tblProductRegistrationCertificates", ["replaces_registration_id"],
    )
    op.add_column(
        "tblLiteratureMonitoringPlans",
        sa.Column("separate_forms", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    source = op.create_table(
        "tblLiteratureSources",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("source_key", sa.String(64), nullable=False, unique=True),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("url", sa.String(1000)),
        sa.Column("sections", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_by", sa.String(36)),
        sa.Column("delete_reason", sa.Text()),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    now = datetime.now(timezone.utc)
    op.bulk_insert(source, [
        {
            "id": str(uuid4()), "category": category, "name": name, "url": url, "sections": sections,
            "source_key": hashlib.sha256(unicodedata.normalize("NFKC", name).casefold().encode()).hexdigest(),
            "created_at": now, "updated_at": now, "is_active": True, "is_deleted": False, "version": 1,
        }
        for category, name, url, sections in SOURCES
    ])


def downgrade():
    tables = (
        ("tblProductRegistrationCertificates", "replaces_registration_id IS NOT NULL"),
        ("tblLiteratureMonitoringPlans", "separate_forms"),
        ("tblLiteratureSources", "version > 1 OR is_deleted"),
    )
    connection = op.get_bind()
    if any(connection.execute(sa.text(f'SELECT 1 FROM "{name}" WHERE {condition} LIMIT 1')).first()
           for name, condition in tables) or connection.execute(
        sa.text('SELECT COUNT(*) FROM "tblLiteratureSources"')
    ).scalar_one() != len(SOURCES):
        raise RuntimeError("Export monitoring settings and registration links before downgrading.")
    op.drop_table("tblLiteratureSources")
    op.drop_column("tblLiteratureMonitoringPlans", "separate_forms")
    op.drop_index("ix_tblProductRegistrationCertificates_replaces_registration_id", table_name="tblProductRegistrationCertificates")
    if connection.dialect.name != "sqlite":
        op.drop_constraint("fk_registration_replaces", "tblProductRegistrationCertificates", type_="foreignkey")
    op.drop_column("tblProductRegistrationCertificates", "replaces_registration_id")
