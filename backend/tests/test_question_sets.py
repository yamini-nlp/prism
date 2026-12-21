import json

import pytest

from core import question_sets as qs
from core.errors import ValidationAppError
from core.models import QuestionSet
from sqlalchemy import select

KNOWN = {"photosynthesis.txt", "roman_empire.txt"}


def good(question="What is RuBisCO?", source="photosynthesis.txt"):
    return {"question": question, "expected_answer": "An enzyme.", "expected_source": source}


def errors_of(filename, content):
    with pytest.raises(ValidationAppError) as raised:
        qs.parse_question_file(filename, content if isinstance(content, bytes) else content.encode(), KNOWN)
    return raised.value.details["errors"]


def test_valid_json_matches_the_dataset_format():
    fmt, items = qs.parse_question_file("set.json", json.dumps([good(), {"question": "Capital of Mars?", "answerable": False, "topic": "x"}]).encode(), KNOWN)
    assert fmt == "json"
    assert items[0] == {"question": "What is RuBisCO?", "answerable": True, "expected_answer": "An enzyme.", "expected_source": "photosynthesis.txt"}
    assert items[1] == {"question": "Capital of Mars?", "answerable": False, "topic": "x"}


def test_valid_csv_with_bom_and_flexible_headers():
    text = "\ufeffQuestion, Expected Answer ,expected-source,Answerable\nWhat is RuBisCO?,An enzyme.,photosynthesis.txt,yes\nUnknown thing?,,,no\n"
    fmt, items = qs.parse_question_file("set.csv", text.encode("utf-8"), KNOWN)
    assert fmt == "csv"
    assert [i["answerable"] for i in items] == [True, False]
    assert items[0]["expected_source"] == "photosynthesis.txt"


def test_json_errors_name_the_row_and_field():
    errors = errors_of("set.json", json.dumps([good(), {"question": "  "}, {"question": "Q?", "expected_answer": "A", "expected_source": "nope.txt"}, "text", good("what is rubisco?  ")]))
    pairs = {(e["row"], e["field"]) for e in errors}
    assert (2, "question") in pairs
    assert (3, "expected_source") in pairs
    assert (4, None) in pairs
    duplicate = [e for e in errors if e["row"] == 5][0]
    assert "repeats row 1" in duplicate["message"]
    unknown = [e for e in errors if e["row"] == 3][0]
    assert "photosynthesis.txt" in unknown["message"]


def test_csv_errors_use_spreadsheet_row_numbers():
    text = "question,expected_answer,expected_source,answerable\nQ1?,A,photosynthesis.txt,true\n\nQ2?,,photosynthesis.txt,maybe\nQ3?,A,roman_empire.txt,true,extra\nQ1?,A,photosynthesis.txt,true\n"
    errors = errors_of("set.csv", text)
    by_row = {e["row"]: e for e in errors}
    assert by_row[4]["field"] == "answerable"
    assert "values but the header has" in by_row[5]["message"]
    assert "repeats row 2" in by_row[6]["message"]


def test_csv_missing_columns_and_empty_file():
    errors = errors_of("set.csv", "question,expected_answer\nQ?,A\n")
    assert errors[0]["row"] == 1 and "expected_source" in errors[0]["message"]
    assert "empty" in errors_of("set.csv", "")[0]["message"]
    assert "non-empty list" in errors_of("set.csv", "question,expected_answer,expected_source\n")[0]["message"]


def test_file_level_problems():
    assert "Upload a .json" in errors_of("set.txt", "x")[0]["message"]
    assert "not valid JSON" in errors_of("set.json", "{oops")[0]["message"]
    assert "list of questions" in errors_of("set.json", "{}")[0]["message"]
    assert "UTF-8" in errors_of("set.json", b"\xff\xfe\x00")[0]["message"]
    assert "larger than" in errors_of("set.json", b" " * (qs.MAX_FILE_BYTES + 1))[0]["message"]
    too_many = json.dumps([good(f"Question {i}?") for i in range(qs.MAX_QUESTIONS + 1)])
    assert "limit is" in errors_of("set.json", too_many)[0]["message"]


def test_unanswerable_needs_no_answer_and_answerable_flag_must_be_boolean():
    _, items = qs.parse_question_file("set.json", json.dumps([{"question": "Q?", "answerable": False}]).encode(), KNOWN)
    assert items == [{"question": "Q?", "answerable": False}]
    errors = errors_of("set.json", json.dumps([{"question": "Q?", "answerable": "no", "expected_answer": "A", "expected_source": "photosynthesis.txt"}]))
    assert errors[0]["field"] == "answerable"


def test_length_limits_and_error_cap():
    long_q = "x" * (qs.MAX_QUESTION_CHARS + 1)
    assert "limit is" in errors_of("set.json", json.dumps([good(long_q)]))[0]["message"]
    many_bad = json.dumps([{"question": ""} for _ in range(80)])
    with pytest.raises(ValidationAppError) as raised:
        qs.parse_question_file("set.json", many_bad.encode(), KNOWN)
    details = raised.value.details
    assert len(details["errors"]) == qs.MAX_REPORTED_ERRORS and details["truncated"] is True and details["total_errors"] == 240


def test_name_rules():
    assert qs.normalize_name("  My   set ") == "My set"
    for bad in ("", "   ", "x" * 121):
        with pytest.raises(ValidationAppError):
            qs.normalize_name(bad)


def upload(client, headers, name, filename, content, content_type="application/octet-stream"):
    return client.post("/api/v1/question-sets/", headers=headers, data={"name": name}, files={"file": (filename, content, content_type)})


VALID_JSON = json.dumps([good("What does RuBisCO fix?"), {"question": "Boiling point of unobtainium?", "answerable": False}])


async def test_create_list_get_delete_roundtrip(client, auth_headers, clean_eval_runs):
    created = await upload(client, auth_headers, "Mine", "set.json", VALID_JSON)
    assert created.status_code == 201
    body = created.json()
    assert body["question_count"] == 2 and body["unanswerable_count"] == 1 and body["source_format"] == "json"
    listed = (await client.get("/api/v1/question-sets/", headers=auth_headers)).json()
    assert [s["id"] for s in listed] == [body["id"]]
    detail = (await client.get(f"/api/v1/question-sets/{body['id']}", headers=auth_headers)).json()
    assert len(detail["questions"]) == 2
    deleted = await client.delete(f"/api/v1/question-sets/{body['id']}", headers=auth_headers)
    assert deleted.status_code == 200
    assert (await client.get(f"/api/v1/question-sets/{body['id']}", headers=auth_headers)).status_code == 404


async def test_csv_upload_is_saved(client, auth_headers, clean_eval_runs):
    csv_text = "question,expected_answer,expected_source\nWhat does RuBisCO fix?,Carbon dioxide.,photosynthesis.txt\n"
    created = await upload(client, auth_headers, "From CSV", "set.csv", csv_text, "text/csv")
    assert created.status_code == 201 and created.json()["source_format"] == "csv"


async def test_invalid_file_returns_per_row_errors_and_saves_nothing(client, auth_headers, db_session, clean_eval_runs):
    response = await upload(client, auth_headers, "Broken", "set.json", json.dumps([good(), {"question": ""}]))
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"]["errors"][0] == {"row": 2, "field": "question", "message": "question is required."}
    assert (await db_session.execute(select(QuestionSet))).first() is None


async def test_other_users_get_404_and_see_nothing(client, auth_headers, second_auth_headers, clean_eval_runs):
    created = (await upload(client, auth_headers, "Private", "set.json", VALID_JSON)).json()
    path = f"/api/v1/question-sets/{created['id']}"
    assert (await client.get(path, headers=second_auth_headers)).status_code == 404
    assert (await client.delete(path, headers=second_auth_headers)).status_code == 404
    assert (await client.post(f"{path}/run", headers=second_auth_headers)).status_code == 404
    assert (await client.get("/api/v1/question-sets/", headers=second_auth_headers)).json() == []
    assert (await client.get("/api/v1/question-sets/not-a-uuid", headers=auth_headers)).status_code == 404
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=auth_headers)).status_code == 200


async def test_duplicate_name_and_per_user_limit(client, auth_headers, second_auth_headers, monkeypatch, clean_eval_runs):
    assert (await upload(client, auth_headers, "Same", "set.json", VALID_JSON)).status_code == 201
    duplicate = await upload(client, auth_headers, "Same", "set.json", VALID_JSON)
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "duplicate_name"
    assert (await upload(client, second_auth_headers, "Same", "set.json", VALID_JSON)).status_code == 201
    from routes import question_sets as route_module
    monkeypatch.setattr(route_module, "MAX_SETS_PER_USER", 1)
    limited = await upload(client, auth_headers, "Another", "set.json", VALID_JSON)
    assert limited.status_code == 409 and limited.json()["error"]["code"] == "question_set_limit"


async def test_bad_name_and_unsupported_type_are_rejected(client, auth_headers, clean_eval_runs):
    assert (await upload(client, auth_headers, "  ", "set.json", VALID_JSON)).status_code == 422
    assert (await upload(client, auth_headers, "Ok", "set.xlsx", b"x")).status_code == 422
