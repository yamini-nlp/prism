import csv
import io
import json
import re
from typing import Any, NoReturn, Optional

from core.errors import ValidationAppError

MAX_QUESTIONS = 100
MAX_FILE_BYTES = 512 * 1024
MAX_QUESTION_CHARS = 1000
MAX_ANSWER_CHARS = 2000
MAX_NAME_CHARS = 120
MAX_REPORTED_ERRORS = 50

CSV_REQUIRED_COLUMNS = ("question", "expected_answer", "expected_source")
CSV_KNOWN_COLUMNS = CSV_REQUIRED_COLUMNS + ("answerable", "topic")

TRUE_WORDS = frozenset({"true", "yes", "y", "1"})
FALSE_WORDS = frozenset({"false", "no", "n", "0"})


def row_error(row: Optional[int], field: Optional[str], message: str) -> dict:
    return {"row": row, "field": field, "message": message}


def raise_validation(message: str, errors: list[dict]) -> NoReturn:
    shown = errors[:MAX_REPORTED_ERRORS]
    raise ValidationAppError(
        message,
        details={"errors": shown, "total_errors": len(errors), "truncated": len(errors) > len(shown)},
    )


def normalize_name(raw: Any) -> str:
    name = " ".join(str(raw or "").split())
    if not name:
        raise_validation("The question set name is not valid.", [row_error(None, "name", "Give the question set a name.")])
    if len(name) > MAX_NAME_CHARS:
        raise_validation("The question set name is not valid.", [row_error(None, "name", f"The name must be at most {MAX_NAME_CHARS} characters.")])
    return name


def _question_key(question: str) -> str:
    return " ".join(question.lower().split())


def _text_field(entry: dict, field: str, row: int, errors: list[dict], required: bool, limit: int) -> Optional[str]:
    value = entry.get(field)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            errors.append(row_error(row, field, f"{field} is required."))
        return None
    if not isinstance(value, str):
        errors.append(row_error(row, field, f"{field} must be text."))
        return None
    cleaned = value.strip()
    if len(cleaned) > limit:
        errors.append(row_error(row, field, f"{field} is {len(cleaned)} characters long; the limit is {limit}."))
        return None
    return cleaned


def validate_entries(raw: Any, known_sources: set[str], row_numbers: Optional[list[int]] = None) -> tuple[list[dict], list[dict]]:
    if not isinstance(raw, list) or not raw:
        return [], [row_error(None, None, "The file must contain a non-empty list of questions.")]
    errors: list[dict] = []
    if len(raw) > MAX_QUESTIONS:
        errors.append(row_error(None, None, f"The file has {len(raw)} questions; the limit is {MAX_QUESTIONS}."))
    allowed = ", ".join(sorted(known_sources))
    items: list[dict] = []
    seen: dict[str, int] = {}
    for offset, entry in enumerate(raw[: MAX_QUESTIONS + 1]):
        row = row_numbers[offset] if row_numbers is not None else offset + 1
        before = len(errors)
        if not isinstance(entry, dict):
            errors.append(row_error(row, None, "Each question must be an object with a question field."))
            continue
        question = _text_field(entry, "question", row, errors, True, MAX_QUESTION_CHARS)
        answerable_raw = entry.get("answerable")
        answerable = True
        if answerable_raw is not None:
            if isinstance(answerable_raw, bool):
                answerable = answerable_raw
            else:
                errors.append(row_error(row, "answerable", "answerable must be true or false."))
        expected_answer = _text_field(entry, "expected_answer", row, errors, answerable, MAX_ANSWER_CHARS)
        expected_source = _text_field(entry, "expected_source", row, errors, answerable, 255)
        if answerable and expected_source is not None and expected_source not in known_sources:
            errors.append(row_error(row, "expected_source", f"'{expected_source}' is not a sample document. Use one of: {allowed}."))
        topic = entry.get("topic")
        if topic is not None and not isinstance(topic, str):
            errors.append(row_error(row, "topic", "topic must be text."))
        if question is not None:
            key = _question_key(question)
            if key in seen:
                errors.append(row_error(row, "question", f"This question repeats row {seen[key]}."))
            else:
                seen[key] = row
        if len(errors) != before or question is None:
            continue
        item: dict[str, Any] = {"question": question, "answerable": answerable}
        if expected_answer:
            item["expected_answer"] = expected_answer
        if expected_source and answerable:
            item["expected_source"] = expected_source
        if isinstance(topic, str) and topic.strip():
            item["topic"] = topic.strip()[:255]
        items.append(item)
    return items, errors


def _parse_json(text: str) -> tuple[Optional[list], list[dict]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, [row_error(None, None, f"The file is not valid JSON (line {exc.lineno}, column {exc.colno}): {exc.msg}.")]
    if not isinstance(data, list):
        return None, [row_error(None, None, "The top level of the JSON file must be a list of questions, the same format as eval/dataset.json.")]
    return data, []


def _normalize_header(name: Optional[str]) -> str:
    return re.sub(r"[\s-]+", "_", (name or "").strip().lower())


def _parse_csv(text: str) -> tuple[Optional[list], list[int], list[dict]]:
    reader = csv.reader(io.StringIO(text))
    try:
        header_row = next(reader)
    except StopIteration:
        return None, [], [row_error(None, None, "The CSV file is empty.")]
    except csv.Error as exc:
        return None, [], [row_error(None, None, f"The CSV file could not be read: {exc}.")]
    header = [_normalize_header(cell) for cell in header_row]
    missing = [column for column in CSV_REQUIRED_COLUMNS if column not in header]
    if missing:
        found = ", ".join(cell for cell in header if cell) or "none"
        return None, [], [row_error(1, None, f"The header row is missing: {', '.join(missing)}. Columns found: {found}.")]
    repeated = sorted({cell for cell in header if cell and header.count(cell) > 1})
    if repeated:
        return None, [], [row_error(1, None, f"The header row repeats: {', '.join(repeated)}.")]
    entries: list[dict] = []
    row_numbers: list[int] = []
    errors: list[dict] = []
    try:
        for index, cells in enumerate(reader):
            row = index + 2
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) > len(header) and any(cell.strip() for cell in cells[len(header):]):
                errors.append(row_error(row, None, f"This row has {len(cells)} values but the header has {len(header)} columns."))
                continue
            entry: dict[str, Any] = {}
            for position, column in enumerate(header):
                if column in CSV_KNOWN_COLUMNS:
                    entry[column] = cells[position].strip() if position < len(cells) else ""
            if "answerable" in entry:
                word = str(entry["answerable"]).lower()
                if word == "" or word in TRUE_WORDS:
                    entry["answerable"] = True
                elif word in FALSE_WORDS:
                    entry["answerable"] = False
                else:
                    errors.append(row_error(row, "answerable", "answerable must be true, false, yes, no, 1 or 0."))
                    continue
            entries.append(entry)
            row_numbers.append(row)
    except csv.Error as exc:
        errors.append(row_error(None, None, f"The CSV file could not be read: {exc}."))
    return entries, row_numbers, errors


def detect_format(filename: str) -> Optional[str]:
    lowered = (filename or "").lower()
    if lowered.endswith(".json"):
        return "json"
    if lowered.endswith(".csv"):
        return "csv"
    return None


def parse_question_file(filename: str, content: bytes, known_sources: set[str]) -> tuple[str, list[dict]]:
    fmt = detect_format(filename)
    if fmt is None:
        raise_validation("Unsupported file type.", [row_error(None, "file", "Upload a .json file (same format as eval/dataset.json) or a .csv file.")])
    if len(content) > MAX_FILE_BYTES:
        raise_validation("The file is too large.", [row_error(None, "file", f"The file is larger than {MAX_FILE_BYTES // 1024} KB.")])
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise_validation("The file could not be read.", [row_error(None, "file", "The file must be UTF-8 text.")])
    parse_errors: list[dict] = []
    row_numbers: Optional[list[int]] = None
    if fmt == "json":
        entries, parse_errors = _parse_json(text)
    else:
        entries, row_numbers, parse_errors = _parse_csv(text)
    if entries is None:
        raise_validation("The question file could not be read.", parse_errors)
    items, entry_errors = validate_entries(entries, known_sources, row_numbers)
    errors = parse_errors + entry_errors
    if errors:
        errors.sort(key=lambda e: (e["row"] is None, e["row"] or 0))
        raise_validation(f"The question file has {len(errors)} error(s). Nothing was saved.", errors)
    return fmt, items
