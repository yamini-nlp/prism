import json
from unittest.mock import MagicMock

import pytest

from routes import summary

TEXT = "This study measures how soil moisture changes crop yield across twelve farms over three growing seasons. " * 2


def install(monkeypatch, content=None, error=None):
    calls = []

    async def create(*args, **kwargs):
        calls.append(kwargs)
        if error is not None:
            raise error
        response = MagicMock()
        response.choices = [MagicMock(message=MagicMock(content=content))]
        return response

    monkeypatch.setattr(summary.client.chat.completions, "create", create)
    return calls


async def post(client, headers, text=TEXT):
    return await client.post("/api/v1/summary/", headers=headers, json={"text": text, "source": "soil.txt"})


def test_parse_summary_reads_fenced_json():
    payload = {"tldr": "Short.", "key_concepts": ["soil", 3], "methodology": ["Field", "trial."], "results": None, "limitations": 5}
    result = summary.parse_summary(f"```json\n{json.dumps(payload)}\n```")
    assert result.tldr == "Short."
    assert result.key_concepts == ["soil", "3"]
    assert result.methodology == "Field trial."
    assert result.results == ""
    assert result.limitations == "5"


@pytest.mark.parametrize("raw", ["this is not json", '["a", "list"]'])
def test_parse_summary_falls_back_when_the_reply_is_unusable(raw):
    result = summary.parse_summary(raw)
    assert result.tldr.startswith("Summary could not be parsed")
    assert result.methodology == raw
    assert result.key_concepts == []


def test_parse_summary_ignores_concepts_that_are_not_a_list():
    assert summary.parse_summary('{"key_concepts": "soil"}').key_concepts == []


async def test_summary_requires_authentication(client):
    assert (await post(client, {})).status_code == 401


async def test_summary_returns_the_parsed_result(client, auth_headers):
    response = await post(client, auth_headers)
    assert response.status_code == 200
    assert response.json()["source"] == "soil.txt"
    assert response.json()["summary"]["tldr"] == "Mocked summary."


async def test_summary_rejects_short_text(client, auth_headers, monkeypatch):
    calls = install(monkeypatch, content="{}")
    response = await post(client, auth_headers, "too short")
    assert response.status_code == 422
    assert calls == []


async def test_summary_truncates_long_documents(client, auth_headers, monkeypatch):
    calls = install(monkeypatch, content='{"tldr": "ok"}')
    response = await post(client, auth_headers, "a" * 12000 + "TAIL")
    assert response.status_code == 200
    prompt = calls[0]["messages"][1]["content"]
    assert prompt.endswith("a" * 100)
    assert "TAIL" not in prompt


@pytest.mark.parametrize("content,error", [(None, RuntimeError("groq down")), ("   ", None), (None, None)])
async def test_summary_reports_upstream_failures(client, auth_headers, monkeypatch, content, error):
    install(monkeypatch, content=content, error=error)
    response = await post(client, auth_headers)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "summary_generation_failed"
