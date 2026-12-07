#!/usr/bin/env python3
"""
The knowledge store (shared/utils/knowledge_store.py), on a real database.

On SQLite in the ordinary tests, by scan, or with sqlite-vec where this Python loads
it. CI runs it on PostgreSQL (with and without pgvector) and MySQL too, with
MATE_MIGRATIONS_URL set to a server on which it may create and drop databases; where
the server offers pgvector, the test database installs it.

Embeddings are faked: a word's vector is its concept's, so "puppy" is near "dog" and
a search by meaning finds what a search by keyword can't.
"""

import os
import sys
import tempfile
import unittest
import uuid
import zlib
from typing import Any, List, Optional
from unittest.mock import patch

import numpy as np
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shared.utils import knowledge_store as ks
from shared.utils.migration_system import MigrationSystem
from shared.utils.models import KnowledgeChunk, KnowledgeDocument, KnowledgeSource

URL = os.getenv("MATE_MIGRATIONS_URL")

CONCEPTS = {
    "dog": "dog", "dogs": "dog", "puppy": "dog", "canine": "dog",
    "invoice": "bill", "invoices": "bill", "bill": "bill", "billing": "bill",
    "refund": "refund", "refunds": "refund", "money": "refund", "back": "refund",
    "train": "train", "railway": "train", "rail": "train",
}


def fake_embed(texts: List[str], context: Any = None, model: Optional[str] = None,
               dimensions: Optional[int] = None) -> List[List[float]]:
    size = dimensions or 768
    vectors = []
    for content in texts:
        vector = np.zeros(size, dtype=np.float64)
        for word in ks._terms(content):
            concept = CONCEPTS.get(word, word)
            vector[zlib.crc32(concept.encode()) % size] += 1.0
        vector[size - 1] += 0.01  # never a zero vector
        vectors.append(vector.tolist())
    return vectors


class KnowledgeStoreCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        if URL:
            server = create_engine(URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
            name = f"mate_test_{uuid.uuid4().hex[:12]}"
            with server.connect() as db:
                db.execute(text(f"CREATE DATABASE {name}"))
            cls._server, cls._name = server, name
            url = make_url(URL).set(database=name)
        else:
            cls._folder = tempfile.TemporaryDirectory()
            url = make_url("sqlite:///" + os.path.join(cls._folder.name, "mate.db"))
        cls.engine = create_engine(url, poolclass=NullPool)
        if cls.engine.dialect.name == "sqlite":
            event.listen(cls.engine, "connect", lambda connection, _: ks.load_sqlite_vec(connection))
        if cls.engine.dialect.name == "postgresql":
            try:
                with cls.engine.begin() as db:
                    db.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            except Exception:
                pass  # a server without pgvector: the store scans
        from types import SimpleNamespace
        MigrationSystem(database_client=SimpleNamespace(_engine=cls.engine)).run_migrations()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.dispose()
        if URL:
            with cls._server.connect() as db:
                db.execute(text(f"DROP DATABASE {cls._name}"))
        else:
            cls._folder.cleanup()

    def setUp(self) -> None:
        self.session = Session(self.engine)
        self.addCleanup(self.session.close)
        self.way = ks.vector_way(self.session)
        with self.engine.begin() as db:
            for table in ("knowledge_chunks", "knowledge_documents", "knowledge_sources"):
                db.execute(text(f"DELETE FROM {table}"))
            if self.engine.dialect.name == "sqlite":
                db.execute(text("DELETE FROM knowledge_chunks_fts"))
            if self.way == "pgvector":
                db.execute(text("DELETE FROM knowledge_chunk_vectors"))
        embed = patch("shared.utils.embedding_service.embed_texts", side_effect=fake_embed)
        self.embed = embed.start()
        self.addCleanup(embed.stop)
        env = patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "off"})
        env.start()
        self.addCleanup(env.stop)

    def source(self, workspace_id: int = 1, project_id: int = 1, model: Optional[str] = None,
               name: str = "Docs") -> KnowledgeSource:
        source = KnowledgeSource(workspace_id=workspace_id, project_id=project_id, kind="upload",
                                 name=name, embedding_model=model)
        self.session.add(source)
        self.session.flush()
        return source

    def write(self, source: KnowledgeSource, external_id: str, content: str) -> bool:
        _, changed = ks.write_document(self.session, source, external_id, content,
                                       title=external_id.title(), url=f"https://example.test/{external_id}")
        self.session.commit()
        return changed

    def search(self, query: str, workspace_id: int = 1, project_id: int = 1, k: int = 3, **kwargs: Any):
        return ks.search(self.session, workspace_id, project_id, query, k=k, **kwargs)


class TestSplitting(unittest.TestCase):

    def test_pieces_keep_every_word_within_the_size(self) -> None:
        content = "\n\n".join(
            [("Word " * 50).strip() + ".", ("Long sentence " * 400).strip() + ".", "Short one.", ("x" * 3000)])
        chunks = ks.split_text(content, size=500)
        self.assertTrue(all(len(c) <= 500 for c in chunks), [len(c) for c in chunks])
        self.assertEqual("".join(content.split()), "".join("".join(chunks).split()))

    def test_small_paragraphs_share_a_chunk(self) -> None:
        self.assertEqual(ks.split_text("One.\n\nTwo.\n\n\nThree."), ["One.\n\nTwo.\n\nThree."])
        self.assertEqual(ks.split_text("  \n\n "), [])


class TestSettings(unittest.TestCase):

    def test_off_by_default_and_a_source_names_its_own(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KNOWLEDGE_EMBEDDING_MODEL", None)
            self.assertIsNone(ks.default_embedding_model())
            self.assertIsNone(ks.embedding_model_of(KnowledgeSource()))
            self.assertEqual(ks.embedding_model_of(KnowledgeSource(embedding_model="ollama/bge-m3")),
                             "ollama/bge-m3")
        with patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "gemini/gemini-embedding-001",
                                     "EMBEDDING_MODEL": "off"}):
            self.assertEqual(ks.embedding_model_of(KnowledgeSource()), "gemini/gemini-embedding-001")
            self.assertIsNone(ks.embedding_model_of(KnowledgeSource(embedding_model="off")))


class TestKnowledgeStore(KnowledgeStoreCase):

    def test_without_a_model_a_source_is_searched_by_keyword(self) -> None:
        source = self.source()
        self.write(source, "pets", "Our office welcomes a dog on Fridays.")
        self.write(source, "billing", "Every invoice is due in 30 days.")
        self.embed.assert_not_called()
        chunks = self.session.query(KnowledgeChunk).all()
        self.assertTrue(chunks and all(c.embedding is None for c in chunks))

        found = self.search("invoice due")
        self.assertEqual(found[0]["title"], "Billing")
        self.assertEqual(found[0]["found_by"], ["keyword"])
        self.assertEqual(found[0]["url"], "https://example.test/billing")
        self.assertEqual(self.search("puppy"), [])

    def test_with_a_model_a_search_finds_by_meaning(self) -> None:
        with patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "test/embedder"}):
            source = self.source()
            self.write(source, "pets", "Our office welcomes a dog on Fridays.")
            self.write(source, "billing", "Every invoice is due in 30 days.")
            self.write(source, "travel", "Staff travel by railway when they can.")
            chunk = self.session.query(KnowledgeChunk).filter_by(chunk_index=0).first()
            self.assertEqual((chunk.embedding_model, chunk.dimensions, len(chunk.embedding)),
                             ("test/embedder", 768, 768 * 4))
            self.assertEqual(self.embed.call_args.kwargs["dimensions"], 768)

            found = self.search("puppy")
            self.assertEqual(found[0]["title"], "Pets")
            self.assertEqual(found[0]["found_by"], ["vector"])
            both = self.search("invoice")
            self.assertEqual(both[0]["title"], "Billing")
            self.assertEqual(both[0]["found_by"], ["vector", "keyword"])

    def test_a_source_overrides_the_installation(self) -> None:
        with patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "test/embedder"}):
            keyword_only = self.source(model="off", name="Plain")
            self.write(keyword_only, "pets", "Our office welcomes a dog on Fridays.")
        own = self.source(model="test/own", name="Own")
        self.write(own, "travel", "Staff travel by railway when they can.")
        rows = {c.source_id: c for c in self.session.query(KnowledgeChunk).all()}
        self.assertIsNone(rows[keyword_only.id].embedding)
        self.assertEqual(rows[own.id].embedding_model, "test/own")
        self.assertEqual(self.search("train")[0]["source_id"], own.id)

    def test_naming_a_model_later_embeds_the_chunks(self) -> None:
        source = self.source()
        self.write(source, "pets", "Our office welcomes a dog on Fridays.")
        self.assertEqual(ks.embed_pending(self.session, source), 0)
        source.embedding_model = "test/embedder"
        self.assertEqual(ks.embed_pending(self.session, source), 1)
        self.session.commit()
        self.assertEqual(self.search("puppy")[0]["found_by"], ["vector"])
        # Changing the model re-embeds; nothing is left to do after
        source.embedding_model = "test/other"
        self.assertEqual(ks.embed_pending(self.session, source), 1)
        self.assertEqual(ks.embed_pending(self.session, source), 0)

    def test_a_failed_embedding_leaves_the_chunks_to_keyword_search(self) -> None:
        source = self.source(model="test/embedder")
        with patch("shared.utils.embedding_service.embed_texts", return_value=None):
            self.write(source, "pets", "Our office welcomes a dog on Fridays.")
            self.assertEqual(self.search("dog")[0]["found_by"], ["keyword"])
        self.assertEqual(ks.embed_pending(self.session, source), 1)

    def test_rewriting_a_document(self) -> None:
        source = self.source(model="test/embedder")
        self.assertTrue(self.write(source, "policy", "Refunds take five days."))
        calls = self.embed.call_count
        self.assertFalse(self.write(source, "policy", "Refunds take five days."))
        self.assertEqual(self.embed.call_count, calls)

        self.assertTrue(self.write(source, "policy", "Invoices are sent monthly."))
        self.assertEqual(self.session.query(KnowledgeDocument).count(), 1)
        self.assertEqual([c.content for c in self.session.query(KnowledgeChunk).all()],
                         ["Invoices are sent monthly."])
        # A search by meaning always returns the nearest; the old chunk is gone from both lists
        self.assertEqual([r["content"] for r in self.search("refunds five days")], ["Invoices are sent monthly."])
        self.assertEqual(ks._keyword_ids(self.session, 1, 1, [source.id], "refunds five days", 10), [])

    def test_deleting_a_source_deletes_its_documents_and_chunks(self) -> None:
        kept, gone = self.source(model="test/embedder", name="Kept"), self.source(model="test/embedder", name="Gone")
        self.write(kept, "a", "A dog lives here.")
        self.write(gone, "b", "A dog lives there.")
        ks.delete_source(self.session, gone)
        self.session.commit()
        self.assertEqual({c.source_id for c in self.session.query(KnowledgeChunk).all()}, {kept.id})
        self.assertEqual(self.session.query(KnowledgeDocument).count(), 1)
        self.assertEqual([r["source_id"] for r in self.search("dog lives")], [kept.id])
        with self.engine.connect() as db:
            if self.engine.dialect.name == "sqlite":
                self.assertEqual(db.execute(text("SELECT COUNT(*) FROM knowledge_chunks_fts")).scalar(), 1)
            if self.way == "pgvector":
                self.assertEqual(db.execute(text("SELECT COUNT(*) FROM knowledge_chunk_vectors")).scalar(), 1)

    def test_a_search_keeps_to_its_workspace_project_and_sources(self) -> None:
        mine = self.source(workspace_id=1, project_id=1, model="test/embedder")
        other_project = self.source(workspace_id=1, project_id=2, model="test/embedder")
        theirs = self.source(workspace_id=2, project_id=3, model="test/embedder")
        for source in (mine, other_project, theirs):
            self.write(source, "pets", "Our office welcomes a dog on Fridays.")
        self.assertEqual({r["source_id"] for r in self.search("dog puppy", k=10)}, {mine.id})
        self.assertEqual(self.search("dog", workspace_id=2, project_id=1), [])
        self.assertEqual({r["source_id"] for r in self.search("dog", workspace_id=2, project_id=3)}, {theirs.id})
        second = self.source(workspace_id=1, project_id=1, model="test/embedder", name="Second")
        self.write(second, "more", "A dog again.")
        self.assertEqual({r["source_id"] for r in self.search("dog", source_ids=[second.id])}, {second.id})

    def test_a_copy_is_searched_in_its_own_project(self) -> None:
        """copy_source (#555, 2.5): documents, chunks and vectors, nothing embedded again."""
        source = self.source(model="test/embedder")
        self.write(source, "pets", "Our office welcomes a dog on Fridays.")
        self.write(source, "billing", "Every invoice is due in 30 days.")
        calls = self.embed.call_count
        self.assertEqual(ks.embedded_chunks(self.session, [source.id]), 2)
        copy = ks.copy_source(self.session, source, project_id=5, workspace_id=2, created_by="bob")
        self.session.commit()
        self.assertEqual(self.embed.call_count, calls)
        self.assertEqual((copy.workspace_id, copy.project_id, copy.name, copy.created_by), (2, 5, "Docs", "bob"))
        self.assertEqual(self.session.query(KnowledgeDocument).filter_by(source_id=copy.id, project_id=5).count(), 2)
        found = self.search("puppy", workspace_id=2, project_id=5)
        self.assertEqual((found[0]["source_id"], found[0]["title"], found[0]["found_by"]),
                         (copy.id, "Pets", ["vector"]))
        self.assertEqual(self.search("invoice", workspace_id=2, project_id=5)[0]["found_by"], ["vector", "keyword"])
        # The original is where it was, and searched there only
        self.assertEqual({r["source_id"] for r in self.search("dog invoice", k=10)}, {source.id})
        # Deleting the copy leaves the original's index whole
        ks.delete_source(self.session, copy)
        self.session.commit()
        self.assertEqual(self.search("puppy", workspace_id=2, project_id=5), [])
        self.assertEqual(self.search("invoice")[0]["source_id"], source.id)

    def test_a_project_s_knowledge_moves(self) -> None:
        """move_project_knowledge (#555, 2.5): the same rows, in the target project."""
        source = self.source(model="test/embedder")
        self.write(source, "pets", "Our office welcomes a dog on Fridays.")
        other = self.source(project_id=2, model="test/embedder", name="Other")
        self.write(other, "pets", "A dog lives next door.")
        source.workspace_id, source.project_id = 2, 7
        ks.move_project_knowledge(self.session, 1, 7, 2)
        self.session.commit()
        self.assertEqual(self.search("puppy"), [])
        found = self.search("puppy", workspace_id=2, project_id=7)
        self.assertEqual((found[0]["source_id"], found[0]["found_by"]), (source.id, ["vector"]))
        self.assertEqual(self.search("dog", workspace_id=1, project_id=2)[0]["source_id"], other.id)

    def test_the_scan_has_a_limit(self) -> None:
        source = self.source(model="test/embedder")
        with patch.object(ks, "vector_way", return_value="scan"), \
                patch.dict(os.environ, {"KNOWLEDGE_SCAN_MAX_CHUNKS": "2"}):
            self.write(source, "a", "One.")
            with self.assertRaises(ks.KnowledgeLimitError) as raised:
                ks.write_document(self.session, source, "b", "x " * 800 + "\n\n" + "y " * 800)
            self.assertIn("KNOWLEDGE_SCAN_MAX_CHUNKS", str(raised.exception))
            self.session.rollback()
            # Replacing a document counts without its old chunks
            self.write(source, "a", "Two.")
            # A source without a model has no limit
            plain = self.source(model="off", name="Plain")
            self.write(plain, "c", "x " * 800 + "\n\n" + "y " * 800 + "\n\n" + "z " * 800)
        self.assertEqual([c.content for c in self.session.query(KnowledgeChunk).filter_by(source_id=source.id)],
                         ["Two."])
        self.assertGreater(self.session.query(KnowledgeChunk).filter_by(source_id=plain.id).count(), 2)

    def test_pgvector_found_later_gets_the_vectors_stored_before(self) -> None:
        if self.way != "pgvector":
            self.skipTest("the server has no pgvector")
        source = self.source(model="test/embedder")
        self.write(source, "pets", "Our office welcomes a dog on Fridays.")
        with self.engine.begin() as db:
            db.execute(text("DROP TABLE knowledge_chunk_vectors"))
        key = ks._key(self.engine)
        ks._pgvector.pop(key, None)
        ks._hnsw.pop(key, None)
        self.assertIsNotNone(ks.pgvector_version(self.session))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM knowledge_chunk_vectors")).scalar(), 1)
            indexes = db.execute(text("SELECT indexname FROM pg_indexes"
                                      " WHERE tablename = 'knowledge_chunk_vectors'")).scalars().all()
        self.assertIn("ix_knowledge_chunk_vectors_hnsw_768", indexes)
        self.assertEqual(self.search("puppy")[0]["found_by"], ["vector"])

    def test_each_way_finds_the_exact_nearest(self) -> None:
        """The database's way and the scan return the exact top k, on the same data."""
        source = self.source(model="test/embedder")
        rng = np.random.default_rng(7)
        words = list(CONCEPTS) + [f"w{i}" for i in range(60)]
        for i in range(120):
            self.write(source, f"d{i}", " ".join(rng.choice(words, size=12)))
        query = "puppy invoice railway w3"
        target = np.asarray(fake_embed([query])[0], dtype="<f4")
        target /= np.linalg.norm(target)
        chunks = self.session.query(KnowledgeChunk).all()
        scores = {c.id: float(ks._from_blob(c.embedding) @ target) for c in chunks}
        exact = sorted(scores, key=lambda i: -scores[i])[:10]

        blob = ks._to_blob(fake_embed([query])[0])
        ways = {"scan", self.way}
        for way in ways:
            with self.subTest(way=way):
                found = ks._vector_ids(self.session, way, 1, 1, [source.id], "test/embedder", blob, 10)
                # Ties may order differently; the scores must match
                self.assertEqual([round(scores[i], 5) for i in found], [round(scores[i], 5) for i in exact])
                self.session.rollback()


if __name__ == "__main__":
    unittest.main()
