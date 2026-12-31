"""Synthetic data only. Do not include real credentials in test failures."""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_server
from core.indexer import MemoryIndexer
from core.shared import ingest
from core.vault_manager import VaultManager, scrub_secrets

VALUE = "fixture" + "Only42"
REDACTED = "[REDACTED]"


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = VaultManager(self.root / "notes")
        self.idx = MemoryIndexer(self.root / "memory.db")

    def test_structured_credentials(self):
        for key in ("password", "access_token", "token", "client_secret", "secret", "api_key",
                    "accessToken", "authToken", "refreshToken", "clientSecret", "jwtSecret"):
            with self.subTest(key=key):
                sample = {key: 'space " mark ' + VALUE, 'keep': 'unchanged'}
                text = scrub_secrets(json.dumps(sample))
                self.assertEqual(json.loads(text), {key: REDACTED, "keep": "unchanged"})
                self.assertEqual(scrub_secrets(text), text)

    def test_text_and_private_key_blocks(self):
        for key in ("token", "secret", "OPENAI_API_KEY", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"):
            with self.subTest(key=key):
                self.assertNotIn(VALUE, scrub_secrets(key + "=" + VALUE))
        start = "-----BEGIN " + "PRIVATE KEY-----"
        end = "-----END " + "PRIVATE KEY-----"
        self.assertEqual(scrub_secrets(start+"\n"+VALUE+"\n"+end+"\nkeep"), REDACTED+"\nkeep")
        self.assertNotIn(VALUE, scrub_secrets(start+"\n"+VALUE))
        self.assertEqual(scrub_secrets("token count = 64"), "token count = 64")

    def test_session_files_index_and_journal(self):
        stamp = "2026-01-01T00:00:00Z"
        prompt = json.dumps({"access_token": VALUE})
        session = dict(conversation_id="fixture", agent="codex", title="Mind Palace", date=stamp[:10],
                       user_requests=[prompt], turns=[(stamp, "user", prompt)], topics=[],
                       files_touched=["token=" + VALUE], summary=prompt, step_count=1, created_at=stamp)
        self.assertTrue(ingest(self.idx, self.vault, session, "codex", config={}))
        self.assert_clean()
        with closing(sqlite3.connect(self.idx.db_path+".journal.sqlite")) as db:
            self.assertNotIn(VALUE, str(db.execute("SELECT summary,claims FROM turns").fetchall()))

    def test_room_title_section_filename_and_index(self):
        with patch.object(mcp_server, "MemoryIndexer", return_value=self.idx), \
             patch.object(mcp_server, "load_config", return_value={"vault_path": str(self.vault.vault_path)}):
            for name in ("save_obsidian_note", "upsert_room_note"):
                args = dict(title="password=" + VALUE, folder="02_Projects",
                            rel_path="02_Projects/fixture.md", section="token="+VALUE,
                            content="A safe sentence.")
                out = StringIO()
                with redirect_stdout(out):
                    mcp_server.handle_tools_call(1, dict(name=name, arguments=args))
                self.assertNotIn(VALUE, out.getvalue())
                result = json.loads(out.getvalue())["result"]
                if name == "save_obsidian_note":
                    self.assertTrue(result["isError"])
                else:
                    self.assertIn("Updated", result["content"][0]["text"])
        self.assertEqual(len(list((self.vault.vault_path/"02_Projects").glob("*.md"))), 1)
        self.assert_clean()

    def test_direct_sensitive_room_path_rejected(self):
        with self.assertRaises(ValueError):
            self.vault.upsert_room_note("02_Projects/token="+VALUE+".md", "hello")
        self.assert_clean()

    def assert_clean(self):
        for path in self.vault.vault_path.rglob("*.md"):
            self.assertNotIn(VALUE, path.name)
            self.assertNotIn(VALUE, path.read_text(encoding="utf-8"))
        with self.idx.get_connection() as db:
            for row in db.execute("SELECT title,rel_path,content FROM notes"):
                self.assertNotIn(VALUE, str(tuple(row)))
