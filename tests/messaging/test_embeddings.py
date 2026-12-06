"""app.messaging.embeddings with stand-in models: nothing is downloaded."""
import logging
import threading
from pathlib import Path

import numpy as np
import pytest
import sentence_transformers

from app import models
from app.messaging import embeddings
from app.messaging.embeddings import get_model as real_get_model  # taken before conftest replaces it


def test_texts_are_compared_lower_case_with_the_e5_prefix(monkeypatch):
    seen = []

    class Recorder:
        def encode(self, texts, normalize_embeddings=False):
            assert normalize_embeddings
            seen.extend(texts)
            return np.ones((len(texts), embeddings.DIMENSION))
    monkeypatch.setattr(embeddings, "get_model", Recorder)
    [vector] = embeddings.embed(["  Surf Excel 1KG "])
    assert seen == ["query: surf excel 1kg"]
    assert len(vector) == embeddings.DIMENSION and isinstance(vector[0], float)


def test_nothing_to_embed_loads_no_model(monkeypatch):
    monkeypatch.setattr(embeddings, "get_model", lambda: pytest.fail("the model was loaded"))
    assert embeddings.embed([]) == []


def test_preload_loads_the_model_on_its_own_thread(monkeypatch):
    loaded_on = []
    done = threading.Event()

    def load():
        loaded_on.append(threading.current_thread().name)
        done.set()
    monkeypatch.setattr(embeddings, "get_model", load)
    embeddings.preload()
    assert done.wait(5)
    assert loaded_on == ["preload-embeddings"]


def test_a_failed_preload_is_logged_and_nothing_else(monkeypatch, caplog):
    def broken():
        raise OSError("no internet to download the model")
    monkeypatch.setattr(embeddings, "get_model", broken)
    with caplog.at_level(logging.WARNING, logger="orderwise.messaging"):
        embeddings.preload()
        for thread in threading.enumerate():
            if thread.name == "preload-embeddings":
                thread.join(5)
    assert "could not preload" in caplog.text


def test_the_same_text_gives_the_same_unit_vector():
    first, second = embeddings.embed(["Surf", "surf "])
    assert first == second
    assert np.linalg.norm(first) == pytest.approx(1)


def test_the_vector_size_matches_the_database_column():
    assert embeddings.DIMENSION == models.EMBEDDING_DIM
    schema = (Path(__file__).resolve().parents[2] / "schema.sql").read_text(encoding="utf-8")
    assert f"embedding extensions.vector({embeddings.DIMENSION})" in schema


@pytest.mark.parametrize("size, ok", [(embeddings.DIMENSION, True), (768, False)])
def test_the_model_is_loaded_on_cpu_and_its_vector_size_checked(monkeypatch, size, ok):
    made = []

    class FakeTransformer:
        def __init__(self, name, device):
            made.append((name, device))

        def encode(self, texts, **_):
            return np.zeros((len(texts), size))
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", FakeTransformer)
    real_get_model.cache_clear()
    try:
        if ok:
            assert isinstance(real_get_model(), FakeTransformer)
        else:
            with pytest.raises(RuntimeError):
                real_get_model()
    finally:
        real_get_model.cache_clear()
    assert made == [(embeddings.MODEL_NAME, "cpu")]
