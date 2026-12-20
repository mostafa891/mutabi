"""
NexusCRM - Central Query & Arabic Text Normalization Helpers.
Provides unified Arabic text normalization and fuzzy table search (`pg_trgm` + `ILIKE`).
"""

import re

from sqlalchemy import ColumnElement, func, or_

ARABIC_NORM_CHARS = "أإآٱةىؤئ"
ARABIC_REPL_CHARS = "ااااهيءء"


def normalize_arabic_py(text: str) -> str:
    """
    Normalize Arabic text in Python before querying:
    - Strip diacritics and tatweel/kashida.
    - Unify alef forms (alef with hamza above/below, madda, wasla) to bare alef.
    - Unify teh marbuta to heh.
    - Unify alef maksura to yeh and hamza-on-waw/yeh forms to standalone hamza.
    """
    if not text:
        return ""
    # إزالة التشكيل والكشيدة
    cleaned = re.sub(r"[\u064B-\u065F\u0640]", "", text.strip())
    trans = str.maketrans(ARABIC_NORM_CHARS, ARABIC_REPL_CHARS)
    return cleaned.translate(trans)


def normalize_arabic_sql(column: ColumnElement) -> ColumnElement:
    """
    Normalize a SQL text column in PostgreSQL using `translate` and `regexp_replace`
    so hamza, teh marbuta, diacritics, and tatweel variations match queries.
    """
    translated = func.translate(func.coalesce(column, ""), ARABIC_NORM_CHARS, ARABIC_REPL_CHARS)
    return func.regexp_replace(translated, r"[\u064B-\u065F\u0640]", "", "g")


def apply_smart_table_search(query_str: str, *columns: ColumnElement) -> ColumnElement:
    """
    Build a unified search filter across table columns:
    1. Normalizes Arabic characters in both Python and SQL.
    2. Applies `ILIKE` for substring, phone, and reference ID matching.
    3. Adds `pg_trgm` similarity (`>= 0.30`) for queries of 3+ characters to catch typos.
    """
    if not query_str or not query_str.strip() or not columns:
        return or_()

    clean_q = normalize_arabic_py(query_str)
    clauses = []

    for col in columns:
        norm_col = normalize_arabic_sql(col)
        # 1. التطابق الجزئي المطبع
        clauses.append(norm_col.ilike(f"%{clean_q}%"))

        # 2. التطابق الضبابي Trigram للنصوص من 3 أحرف فأكثر
        if len(clean_q) >= 3:
            clauses.append(func.similarity(norm_col, clean_q) >= 0.30)

    return or_(*clauses)
