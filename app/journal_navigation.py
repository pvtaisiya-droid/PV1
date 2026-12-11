"""The journal subsections, shared by desktop and compact navigation."""

JOURNALS = [
    ("messages", "Журналы входящих сообщений", "inbox", "/message-journal", "message_journal"),
    ("monitoring", "Журналы мониторинга", "search-check", "/journals/monitoring", "journal_monitoring"),
    ("reconciliation", "Журналы сверки", "git-compare-arrows", "/journals/reconciliation", "journal_reconciliation"),
    ("signals", "Журнал сигналов", "radar", "/journals/signals", "journal_signals"),
    ("reports", "Журналы отчетов (РООБ, ПООБ)", "files", "/journals/reports", "journal_reports"),
    ("rmp", "Журналы ПУР", "shield-check", "/journals/rmp", "journal_rmp"),
    ("training", "Журналы Обучения", "graduation-cap", "/journals/training", "journal_training"),
    ("quality-control", "Контроль качества", "list-checks", "/journals/quality-control", "journal_quality_control"),
    ("submissions", "Журнал отправок-подач", "send", "/journals/submissions", "journal_submissions"),
    ("office-access", "Журнал доступа в офис", "door-open", "/journals/office-access", "journal_office_access"),
]

QUALITY_TOPICS = {
    "icsr": "ИСНР",
    "audits": "Аудиты и инспекции",
    "capa": "Отклонения и CAPA",
    "documents": "Документы и СОП",
}
