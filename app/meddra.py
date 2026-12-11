"""Local MedDRA ASCII release used to select and resolve current LLTs."""
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass
from functools import lru_cache
from heapq import nsmallest
from pathlib import Path
from threading import Lock

from app.config import get_settings


LOGGER = logging.getLogger(__name__)
CATALOG_UNAVAILABLE = "Справочник MedDRA недоступен."
DICTIONARY_ORIGIN = "meddra_dictionary"
CODE_PATTERN = re.compile(r"[0-9]{8}")
VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+")
LOAD_LOCK = Lock()


@dataclass(frozen=True, slots=True)
class Coding:
    meddra_llt_code: str
    meddra_llt_name: str
    meddra_pt_code: str
    meddra_pt_name: str
    meddra_soc_code: str
    meddra_soc_name: str
    meddra_version: str

    def fields(self):
        return asdict(self)


CODING_FIELDS = tuple(Coding.__dataclass_fields__)


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("ё", "е").split())


def read_rows(path: Path, minimum_fields: int, *, terms: bool = True):
    with path.open(encoding="utf-8-sig") as source:
        for index, line in enumerate(source, 1):
            if not line.strip():
                continue
            fields = line.rstrip("\r\n").split("$")
            if len(fields) < minimum_fields or not fields[1] or (terms and not CODE_PATTERN.fullmatch(fields[0])):
                raise ValueError(f"Invalid MedDRA row in {path.name}:{index}")
            yield fields


class Catalog:
    def __init__(self, directory: Path):
        release, = read_rows(directory / "meddra_release.asc", 2, terms=False)
        self.version, self.language = release[:2]
        if not VERSION_PATTERN.fullmatch(self.version):
            raise ValueError("Invalid MedDRA release version")

        self.soc_names = {row[0]: row[1] for row in read_rows(directory / "soc.asc", 2)}
        self.pt_terms = {row[0]: (row[1], row[3]) for row in read_rows(directory / "pt.asc", 4)}
        self.terms = {}
        self.search_rows = []
        self.llt_to_pt = {}
        for row in read_rows(directory / "llt.asc", 10):
            code, name, pt_code = row[:3]
            status = row[9]
            if code in self.llt_to_pt or status not in {"Y", "N"}:
                raise ValueError("Duplicate MedDRA LLT code or invalid currency flag")
            self.llt_to_pt[code] = pt_code
            if status == "N":
                continue
            pt_name, soc_code = self.pt_terms[pt_code]
            coding = Coding(code, name, pt_code, pt_name, soc_code, self.soc_names[soc_code], self.version)
            self.terms[code] = coding
            self.search_rows.append((normalized(name), normalized(pt_name), coding))
        if not self.terms:
            raise ValueError("MedDRA release contains no current LLTs")

    def search(self, query: str, limit: int = 20) -> list[Coding]:
        query = normalized(query)
        if len(query) < 2:
            return []
        is_code = query.isascii() and query.isdecimal()

        def matches():
            for llt, pt, coding in self.search_rows:
                if is_code:
                    llt, pt = coding.meddra_llt_code, coding.meddra_pt_code
                if llt == query:
                    rank = 0
                elif llt.startswith(query):
                    rank = 1
                elif not is_code and query in llt:
                    rank = 2
                elif pt.startswith(query) or (not is_code and query in pt):
                    rank = 3
                else:
                    continue
                yield rank, len(llt), llt, coding.meddra_llt_code != coding.meddra_pt_code, coding.meddra_llt_code, coding

        return [row[-1] for row in nsmallest(limit, matches())]


@lru_cache(maxsize=2)
def load_catalog(directory: Path) -> Catalog:
    return Catalog(directory)


def local_catalog() -> Catalog:
    return catalog_at(get_settings().storage_root / "meddra")


def catalog_at(directory: Path) -> Catalog:
    try:
        # Concurrent first searches share a single load of the release files.
        with LOAD_LOCK:
            return load_catalog(directory)
    except (OSError, ValueError, KeyError) as exc:
        LOGGER.warning("Unable to load MedDRA at %s: %s", directory, exc)
        raise ValueError(CATALOG_UNAVAILABLE) from exc


def resolve_selection(selection: str) -> tuple[Coding, str]:
    version, _, code = selection.partition(":")
    if not VERSION_PATTERN.fullmatch(version) or not CODE_PATTERN.fullmatch(code):
        raise ValueError("Выберите термин из результатов поиска MedDRA.")
    catalog = local_catalog()
    if version != catalog.version:
        raise ValueError("Версия справочника MedDRA изменилась. Выберите термин заново.")
    coding = catalog.terms.get(code)
    if coding is None:
        raise ValueError("Термин LLT отсутствует среди актуальных терминов MedDRA.")
    return coding, catalog.language
