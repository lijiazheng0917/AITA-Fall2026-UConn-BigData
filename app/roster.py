"""Read a class roster (CSV or Excel) into (name, student ID, budget) rows, and match names at sign-in."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from typing import Any

# Header aliases, in priority order (the first alias found in the file wins). Matching ignores case,
# extra spaces, underscores and anything in parentheses, so "Budget (USD)" counts as "budget".
NAME_ALIASES = ("name", "full name", "student name", "student", "姓名", "名字", "学生姓名")
FIRST_ALIASES = ("first name", "firstname", "given name", "first")
LAST_ALIASES = ("last name", "lastname", "surname", "family name", "last")
# "sis user id" comes before plain "id": in a Canvas export, "ID" is Canvas's internal number,
# which students don't know, while "SIS User ID" is the school's student ID.
ID_ALIASES = ("student id", "studentid", "student no", "student number", "sid", "sis user id", "sis id",
              "id", "netid", "net id", "sis login id", "login id", "username", "学号", "学生编号")
BUDGET_ALIASES = ("budget", "quota", "credit", "额度", "预算")


@dataclass
class RosterRow:
    line: int
    name: str
    student_no: str
    budget: float | None


@dataclass
class RosterParse:
    rows: list[RosterRow]
    messages: list[str]


def normalize_no(value: Any) -> str:
    """Student IDs / NetIDs: drop whitespace, lower-case letters, and undo Excel's '2024001.0'."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = re.sub(r"\s+", "", str(value))
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".")[0]
    return text.lower()


def normalize_name(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def name_tokens(value: Any) -> list[str]:
    return [t for t in re.split(r"[\s,.，、·]+", str(value or "").casefold()) if t]


def names_match(roster_name: str, typed_name: str) -> bool:
    """Lenient name check (the student ID must match exactly, so this is only a second factor).

    Ignores case, spacing, punctuation and word order ("Smith, John" == "John Smith" == "john smith"),
    and allows leaving out middle names ("John Smith" matches "John Michael Smith").
    """
    a, b = name_tokens(roster_name), name_tokens(typed_name)
    if not a or not b:
        return False
    if "".join(a) == "".join(b) or sorted(a) == sorted(b):
        return True
    return len(b) >= 2 and set(b) <= set(a)


def _normalize_header(cell: Any) -> str:
    text = re.sub(r"[（(].*?[)）]", "", str(cell or ""))
    text = re.sub(r"[_\-:：]+", " ", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def _find_column(headers: list[str], aliases: tuple[str, ...], taken: set[int]) -> int | None:
    for alias in aliases:
        for j, header in enumerate(headers):
            if j in taken:
                continue
            if header == alias or (not alias.isascii() and alias in header):
                return j
    return None


def read_tables(filename: str, data: bytes) -> list[tuple[str, list[list[Any]]]]:
    """(sheet name, rows) for every sheet of an Excel file, or the one table of a CSV (sheet name '')."""
    lower = filename.lower()
    if lower.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            return [(ws.title, [list(row) for row in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
        finally:
            wb.close()
    if lower.endswith(".xls"):
        raise ValueError("Old .xls files aren't supported. Please save the file as .xlsx or .csv in Excel.")
    for encoding in ("utf-8-sig", "gb18030", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    return [("", [row for row in csv.reader(io.StringIO(text), dialect)])]


def _read_rows(filename: str, data: bytes) -> list[list[Any]]:
    return read_tables(filename, data)[0][1]


def parse_roster(filename: str, data: bytes) -> RosterParse:
    rows = _read_rows(filename, data)
    numbered = [
        (i + 1, r) for i, r in enumerate(rows)
        if any(c is not None and str(c).strip() for c in r)
    ]
    if not numbered:
        return RosterParse([], ["The file has no data."])

    messages: list[str] = []
    headers = [_normalize_header(c) for c in numbered[0][1]]
    taken: set[int] = set()
    id_col = _find_column(headers, ID_ALIASES, taken)
    if id_col is not None:
        taken.add(id_col)
    name_col = _find_column(headers, NAME_ALIASES, taken)
    first_col = last_col = None
    if name_col is None:
        first_col = _find_column(headers, FIRST_ALIASES, taken)
        last_col = _find_column(headers, LAST_ALIASES, taken | ({first_col} if first_col is not None else set()))
    budget_col = _find_column(headers, BUDGET_ALIASES, taken)

    has_name = name_col is not None or (first_col is not None and last_col is not None)
    if id_col is not None and has_name:
        body = numbered[1:]
    else:
        # No recognizable header: assume the columns are name, student ID, budget (optional).
        name_col, id_col, budget_col, first_col, last_col = 0, 1, 2, None, None
        body = numbered
        first = numbered[0][1]
        if len(first) > 1 and not re.search(r"\d", str(first[1] or "")):
            body = numbered[1:]   # the first row looks like an unrecognized header
        messages.append("Couldn't recognize the header row; reading column 1 as name, column 2 as "
                        "student ID and column 3 (optional) as budget.")

    out: list[RosterRow] = []
    seen: set[str] = set()
    for line, row in body:
        def cell(j: int | None) -> Any:
            return row[j] if j is not None and j < len(row) else None

        if name_col is not None:
            name = normalize_name(cell(name_col))
        else:
            name = normalize_name(f"{cell(first_col) or ''} {cell(last_col) or ''}")
        no = normalize_no(cell(id_col))
        if not name or not no:
            messages.append(f"Row {line} is missing a name or student ID; skipped.")
            continue
        if no in seen:
            messages.append(f"Row {line} repeats student ID {no}; skipped.")
            continue
        seen.add(no)
        budget = None
        raw_budget = cell(budget_col)
        if raw_budget is not None and str(raw_budget).strip():
            try:
                budget = float(str(raw_budget).replace("$", "").replace(",", "").strip())
                if budget < 0:
                    raise ValueError
            except ValueError:
                budget = None
                messages.append(f"Row {line}: budget \"{raw_budget}\" isn't a valid number; using the default.")
        out.append(RosterRow(line, name, no, budget))
    return RosterParse(out, messages)
