import uuid

from core import embedder
from core.db import ensure_session
from core.retrieval import retrieve_context, split_query
from core.verifier import is_abstention


def test_split_query_separates_compound_questions():
    queries = split_query("How many recorders does NRL maintain, and what is the maximum loan period?")
    assert len(queries) == 3


def test_excerpt_wording_counts_as_abstention():
    assert is_abstention("The provided excerpts do not contain any information about the recorders.")


def test_chunk_text_keeps_line_breaks():
    assert "\n" in embedder.chunk_text("Equipment inventory and loans\nPortable audio recorders: 12")[0]


async def test_small_library_is_sent_to_the_model_in_full(db_session, without_reranker):
    session_id = f"test-context-{uuid.uuid4().hex[:10]}"
    await ensure_session(db_session, session_id)
    try:
        chunks = [f"Unrelated filler passage number {i} about general office procedure." for i in range(8)]
        chunks.append("The laboratory keeps 12 portable audio recorders in its inventory.")
        await embedder.embed_and_store(db_session, chunks, source="lab.txt", session_id=session_id)
        results = await retrieve_context(db_session, "How many recorders?", session_id, 2, search=embedder.hybrid_search)
        assert len(results) == len(chunks)
    finally:
        await embedder.reset_storage(db_session, session_id)
