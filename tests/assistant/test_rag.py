"""RAG: chunking, successful retrieval, unsuccessful retrieval, retrieval failure."""

from app.assistant.rag import EXCLUDED_FILES, chunk_markdown, load_chunks
from tests.assistant.conftest import KB_DIR, call, say


def test_chunks_keep_heading_and_never_split_tables():
    filler = "\n".join(f"Line {i} " + "x" * 150 for i in range(8))
    text = f"# SLA\n{filler}\n| P | Target |\n|---|---|\n| P1 | 30 minutes |\n| P2 | 2 hours |\n{filler}"
    chunks = chunk_markdown(text, "sla.md")
    assert len(chunks) > 1
    assert all(c.text.startswith("# SLA") for c in chunks)
    table_chunks = [c for c in chunks if "| P1 |" in c.text]
    assert len(table_chunks) == 1 and "| P2 |" in table_chunks[0].text


def test_evaluation_questions_and_readme_are_not_indexed():
    sources = {c.source for c in load_chunks(KB_DIR)}
    assert sources and not (sources & EXCLUDED_FILES)


def test_ingest_is_skipped_when_nothing_changed(assistant):
    assert assistant.kb.ingest() > 0
    assert assistant.kb.ingest() == 0  # no re-embedding, saves API quota


def test_retrieval_finds_sla_policy(assistant):
    chunks = assistant.kb.retrieve("priority SLA policy initial response target")
    assert chunks and chunks[0].source == "02_priority_and_sla.md"
    assert "30 minutes" in chunks[0].text


def test_retrieval_returns_nothing_for_unrelated_question(assistant):
    assert assistant.kb.retrieve("weather forecast Paris tomorrow") == []


def test_scenario_1_sla_answer_is_grounded_in_retrieved_policy(chat, fake_llm, alice):
    fake_llm.script = [
        call("search_knowledge_base", query="ticket resolution SLA policy response target priority"),
        say("P1 Critical tickets get a first response in 30 minutes (02_priority_and_sla.md)."),
    ]
    result = chat(alice, "What is your ticket resolution or SLA policy?")
    kb_result = fake_llm.tool_results()[0]["result"]
    assert kb_result["found"] is True
    assert any("30 minutes" in p["text"] for p in kb_result["passages"])
    assert "02_priority_and_sla.md" in [s["source"] for s in result["sources"]]
    assert result["toolCalls"] == [{"name": "search_knowledge_base", "ok": True}]


def test_scenario_2_priority_guidelines_are_retrieved(chat, fake_llm, alice):
    fake_llm.script = [
        call("search_knowledge_base", query="priority when issue has widespread impact on all users"),
        say("That is widespread impact, so choose Critical."),
    ]
    chat(alice, "My issue is affecting all users. What priority should I select?")
    passages = fake_llm.tool_results()[0]["result"]["passages"]
    assert any("widespread impact" in p["text"] for p in passages)


def test_scenario_7_unknown_topic_is_reported_as_not_found(chat, fake_llm, alice):
    fake_llm.script = [
        call("search_knowledge_base", query="weather forecast Paris tomorrow"),
        say("That information is not available in the knowledge base."),
    ]
    result = chat(alice, "What's the weather in Paris tomorrow?")
    kb_result = fake_llm.tool_results()[0]["result"]
    assert kb_result["found"] is False and "passages" not in kb_result
    assert result["sources"] == []


def test_retrieval_service_down_is_reported_not_hidden(chat, fake_llm, assistant, alice):
    def broken_retrieve(query):
        from app.assistant.rag import KnowledgeBaseError

        raise KnowledgeBaseError("vector store offline")

    assistant.kb.retrieve = broken_retrieve
    fake_llm.script = [
        call("search_knowledge_base", query="SLA policy"),
        say("I can't reach the knowledge base right now."),
    ]
    result = chat(alice, "What is the SLA policy?")
    assert fake_llm.tool_results()[0]["result"]["error"]["code"] == "KNOWLEDGE_BASE_UNAVAILABLE"
    assert result["sources"] == []
