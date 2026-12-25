"""Knowledge-bank native keyword language (HINDSIGHT_API_KB_NATIVE_LANGUAGE).

Isolated from memory banks' text_search_extension_native_language and session turns, which
keep their own language and the default 'simple' knowledge-bank behavior.
"""

from types import SimpleNamespace

import pytest

from hindsight_api.config import HindsightConfig, clear_config_cache
from hindsight_api.knowledge import store as store_module
from hindsight_api.knowledge.store import PostgresKnowledgeStore, SearchFilters, idf_term_ctes, kb_search_vector_sql


def test_kb_native_language_defaults_to_simple(monkeypatch):
    monkeypatch.delenv("HINDSIGHT_API_KB_NATIVE_LANGUAGE", raising=False)
    monkeypatch.setenv("HINDSIGHT_API_LLM_PROVIDER", "mock")
    config = HindsightConfig.from_env()
    assert config.kb_native_language == "simple"


@pytest.mark.parametrize(("raw", "expected"), [("jiebacfg", "jiebacfg"), ("JiebaCfg", "jiebacfg")])
def test_kb_native_language_loaded_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv("HINDSIGHT_API_KB_NATIVE_LANGUAGE", raw)
    monkeypatch.setenv("HINDSIGHT_API_LLM_PROVIDER", "mock")
    config = HindsightConfig.from_env()
    assert config.kb_native_language == expected


@pytest.mark.parametrize(
    "bad_value",
    ["jieba-cfg", "jiebacfg;drop", "jieba cfg", "1jiebacfg", "", "jiebacfg'"],
)
def test_kb_native_language_rejects_invalid_identifiers(monkeypatch, bad_value):
    monkeypatch.setenv("HINDSIGHT_API_KB_NATIVE_LANGUAGE", bad_value)
    monkeypatch.setenv("HINDSIGHT_API_LLM_PROVIDER", "mock")
    with pytest.raises(ValueError, match="HINDSIGHT_API_KB_NATIVE_LANGUAGE") as exc_info:
        HindsightConfig.from_env()
    assert "jiebacfg" in str(exc_info.value)


def test_kb_native_language_is_not_per_bank_configurable():
    assert "kb_native_language" not in HindsightConfig.get_configurable_fields()


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("simple", "to_tsvector('simple', coalesce(text, ''))"),
        ("jiebacfg", "to_tsvector('jiebacfg', coalesce(text, ''))"),
    ],
)
def test_kb_search_vector_sql_uses_configured_native_language(language, expected):
    config = SimpleNamespace(text_search_extension="native", kb_native_language=language)
    assert kb_search_vector_sql(config, "text") == expected


def test_kb_search_vector_sql_ignores_kb_language_on_other_backends():
    config = SimpleNamespace(text_search_extension="vchord", kb_native_language="jiebacfg")
    assert kb_search_vector_sql(config, "text") == "tokenize(COALESCE(text, ''), 'llmlingua2')::bm25_catalog.bm25vector"


def test_idf_term_ctes_defaults_to_simple():
    """Session turns call idf_term_ctes without a language; that must stay 'simple'."""
    default_sql = " ".join(idf_term_ctes(table="session_turns", bank_param="$1", query_param="$2", n_sql="SELECT 1"))
    explicit_sql = " ".join(
        idf_term_ctes(table="session_turns", bank_param="$1", query_param="$2", n_sql="SELECT 1", language="simple")
    )
    assert default_sql == explicit_sql
    assert "to_tsvector('simple', $2)" in default_sql
    assert "to_tsquery('simple', quote_literal(w.w))" in default_sql
    assert "to_tsquery('simple', string_agg(quote_literal(w), ' | '))" in default_sql


def test_idf_term_ctes_uses_explicit_language():
    sql = " ".join(
        idf_term_ctes(
            table="kb_passages",
            bank_param="$2",
            query_param="$3",
            n_sql="SELECT 1",
            language="jiebacfg",
        )
    )
    assert "to_tsvector('jiebacfg', $3)" in sql
    assert "to_tsquery('jiebacfg', quote_literal(w.w))" in sql
    assert "to_tsquery('jiebacfg', string_agg(quote_literal(w), ' | '))" in sql
    assert "'simple'" not in sql


@pytest.mark.asyncio
async def test_kb_search_sql_uses_kb_language_and_leaves_memory_language_alone(monkeypatch):
    """The search statement's keyword CTEs and score use kb_native_language while memory keeps its own."""
    monkeypatch.setenv("HINDSIGHT_API_KB_NATIVE_LANGUAGE", "jiebacfg")
    monkeypatch.setenv("HINDSIGHT_API_TEXT_SEARCH_EXTENSION_NATIVE_LANGUAGE", "english")
    monkeypatch.setenv("HINDSIGHT_API_TEXT_SEARCH_EXTENSION", "native")
    monkeypatch.setenv("HINDSIGHT_API_LLM_PROVIDER", "mock")
    clear_config_cache()
    captured: list[str] = []

    class _FakeConn:
        async def fetch(self, sql, *args):
            captured.append(sql)
            return [{"term_words": None, "term_idfs": None, "document_id": None}]

    class _FakeAcquire:
        async def __aenter__(self):
            return _FakeConn()

        async def __aexit__(self, *exc):
            return False

    async def _provider():
        return None

    monkeypatch.setattr(store_module, "acquire_with_retry", lambda pool: _FakeAcquire())
    try:
        store = PostgresKnowledgeStore(_provider)
        await store.search(
            "kb-bank",
            [0.0],
            top_k=1,
            filters=SearchFilters(),
            query_text="二甲双胍缓释片",
        )
        assert len(captured) >= 1
        sql = captured[0]
        assert "to_tsvector('jiebacfg', $4)" in sql
        assert "to_tsquery('jiebacfg', quote_literal(w.w))" in sql
        assert "to_tsquery('jiebacfg', string_agg(quote_literal(w), ' | '))" in sql
        assert "to_tsquery('jiebacfg', quote_literal(t.w))" in sql
        assert "'simple'" not in sql
        # The memory bank's own language setting is untouched by the KB setting.
        from hindsight_api.config import get_config

        config = get_config()
        assert config.kb_native_language == "jiebacfg"
        assert config.text_search_extension_native_language == "english"
    finally:
        monkeypatch.undo()
        clear_config_cache()
