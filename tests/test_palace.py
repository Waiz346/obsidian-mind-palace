"""Offline regression suite. All state lives in disposable test directories."""
import gc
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
import benchmark_memory
import install
import mcp_server as mcp
import run_distiller
from core.compressor import MemoryCompressor
from core.distiller import MemoryDistiller
from core.indexer import MemoryIndexer
from core.parsers.antigravity import AntigravityParser
from core.parsers.codex import CodexParser
from core.policy import REVIEW_PREFIX
from core.session_review import acknowledge, analyze, counts, run_review
from core.shared import ingest, project_context, project_for, read_history, report
from core.vault_manager import VaultManager, infer_authority


class TestPalace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(gc.collect)
        self.root = Path(temp.name)
        self.v = VaultManager(self.root / "vault")
        self.i = MemoryIndexer(self.root / "idx.db")
        self.d = MemoryDistiller(self.i.db_path)
        self.config = dict(
            vault_path=str(self.v.vault_path),
            codex_dir=str(self.root),
            antigravity_dir=str(self.root),
            compression_enabled=False,
        )
        self.db = sqlite3.connect(self.root / "thread_history_1.sqlite")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE thread_items(thread_id,item_type,item_json,created_at_ms)")
        self.names = self.root / "session_index.jsonl"
        self.names.write_text("", encoding="utf-8")
        self.parser = CodexParser(self.root)

    def source(self, cid, rows, name="MindPalace"):
        with self.names.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(thread_name=name, id=cid)) + "\n")
        for n, (kind, text, phase) in enumerate(rows):
            self.db.execute(
                "INSERT INTO thread_items VALUES(?,?,?,?)",
                (cid, kind, json.dumps(dict(text=text, phase=phase)), 1700000000000 + n),
            )
        self.db.commit()
        return self.parser.parse_session(dict(id=cid, title=name))

    def ag(self, cid, messages, title="Mind Palace"):
        f = self.root / "brain" / cid / ".system_generated/logs/transcript.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            "\n".join(
                json.dumps(dict(type="USER_INPUT", content=x, created_at=f"2026-12-19T10:01:{n:02d}Z"))
                for n, x in enumerate(messages)
            ),
            encoding="utf-8",
        )
        return AntigravityParser(self.root).parse_session(dict(id=cid, title=title, transcript_path=str(f)))

    def call(self, name, **args):
        output = StringIO()
        with (
            patch.object(mcp, "load_config", return_value=self.config),
            patch.object(mcp, "MemoryIndexer", return_value=self.i),
            redirect_stdout(output),
        ):
            mcp.handle_tools_call(1, dict(name=name, arguments=args))
        return json.loads(output.getvalue())["result"]["content"][0]["text"]

    def test_internal_and_public_turns(self):
        self.assertIsNone(self.source("review", [("userMessage", "payload", None)], "Guardian review"))
        self.assertIsNone(self.source("alternate", [("userMessage", REVIEW_PREFIX + " evidence", None)]))
        data = self.source(
            "normal",
            [
                ("userMessage", "MindPalace", None),
                ("userMessage", "<send_user_message_question_reply>private wrapper", None),
                ("commandExecution", "private tool", None),
                ("agentMessage", "private progress", "commentary"),
                ("agentMessage", "completed public answer", "final_answer"),
            ],
        )
        self.assertNotIn("review", {s["id"] for s in self.parser.list_sessions()})
        self.assertTrue(ingest(self.i, self.v, data, "codex", config=self.config))
        self.assertFalse(ingest(self.i, self.v, data, "background", config=self.config))
        for f in self.v.vault_path.rglob("*.md"):
            self.assertNotIn("private", f.read_text(encoding="utf-8"))
        self.assertIn("completed public answer", self.call("read_obsidian_note", rel_path="90_Logs/Turns/normal#T3"))
        self.assertIn("not found", self.call("read_obsidian_note", rel_path="90_Logs/Turns/normal.md#T2"))
        self.assertNotIn("completed public answer", self.call("read_obsidian_note", rel_path="90_Logs/Turns/normal#T1"))
        self.assertIn("#T3", self.call("get_project_context", project="obsidian_memory"))

    def test_two_agents_conflict_correction_and_secret_scrubbing(self):
        data = self.source("codex", [("userMessage", "Fact: score = 9\npassword=abcdefgh", None)])
        ingest(self.i, self.v, data, "codex", config=self.config)
        msgs = ["[project: obsidian_memory]\nDecision: score = 11"]
        ingest(self.i, self.v, self.ag("ag", msgs), "antigravity", config=self.config)
        self.assertIn("conflict — review", read_history(self.i, "obsidian_memory"))
        ingest(self.i, self.v, self.ag("ag", msgs + ["Correction: score = 12"]), "background", config=self.config)
        self.assertEqual(read_history(self.i, "obsidian_memory").count("superseded"), 2)
        compact = project_context(self.i, self.v, "obsidian_memory")
        self.assertIn("**score** = 12 (reported)", compact)
        self.assertNotIn("**score** = 9", compact)
        for f in self.v.vault_path.rglob("*.md"):
            self.assertNotIn("abcdefgh", f.read_text(encoding="utf-8"))
        self.assertNotIn("Curated", project_context(self.i, self.v, "../secret"))

    def test_opt_out_is_sticky(self):
        for cid, channel in [("a", "antigravity"), ("c", "codex")]:
            data = (
                self.ag(cid, ["[memory off] skip"])
                if cid == "a"
                else self.source(cid, [("userMessage", "[memory off] skip", None)])
            )
            self.assertFalse(ingest(self.i, self.v, data, channel, config=self.config))
            self.assertFalse(ingest(self.i, self.v, self.ag(cid, ["ordinary"]), "background", config=self.config))
            self.assertIsNone(self.i.get_sync_record(cid))
        self.assertFalse(list(self.v.vault_path.rglob("*.md")))

    def test_project_identity_and_dynamic_frontmatter(self):
        (self.v.vault_path / "02_Projects/signal_classifier.md").write_text(
            '---\ntitle: "Signal Classifier"\nkeywords:\n  - "EEG"\n  - "biosignal"\nworkspaces:\n  - "signal-lab"\n---\n# Signal Classifier\n',
            encoding="utf-8",
        )
        p = lambda *r: project_for(dict(title="test", user_requests=r, conversation_id="test"), vault=self.v)
        self.assertEqual(p("improve my mindpalace"), "obsidian_memory")
        self.assertEqual(p("mind-palace"), "obsidian_memory")
        self.assertEqual(p("review the memory palace"), "obsidian_memory")
        self.assertEqual(p("EEG", "[project: drift]"), "signal_classifier")
        self.assertEqual(p("[project: exact]\nEEG"), "exact")
        self.assertEqual(p("EEG\n[project: exact] ignored"), "signal_classifier")

    def test_legacy_view_and_scope(self):
        ingest(self.i, self.v, self.ag("valid", ["MindPalace verified"]), "antigravity", config=self.config)
        rel = "90_Logs/Sessions/2026 - [Codex] Guardian review.md"
        self.i.index_note(rel, "Guardian review", "90_Logs/Sessions", [], [], "secretplaceholder")
        self.i.record_sync("legacy", 5, rel)
        self.i.index_note("90_Logs/Turns/legacy.md", "turns", "90_Logs/Turns", [], [], "secretplaceholder")
        with closing(sqlite3.connect(self.i.db_path + ".journal.sqlite")) as db, db:
            db.execute(
                "INSERT INTO turns VALUES(?,?,?,?,?,?,?,?)",
                ("legacy", 1, "obsidian_memory", "2026-12-20", "codex", "assistant", "secretplaceholder", "[]"),
            )
        gen = "02_Projects/History/obsidian_memory.md"
        f = self.v.vault_path / gen
        f.write_text(f.read_text(encoding="utf-8") + "secretplaceholder", encoding="utf-8")
        before = f.read_bytes()
        self.assertNotIn("secretplaceholder", self.call("read_obsidian_note", rel_path=gen))
        self.assertIn("secretplaceholder", self.call("read_obsidian_note", rel_path=gen, raw=True))
        self.assertEqual(f.read_bytes(), before)
        self.assertEqual(self.i.lexical("secretplaceholder", 5, "all"), [])
        self.assertEqual(json.loads(report(self.i))["excluded_review_ids"], 1)
        self.assertEqual(self.i.lexical("verified", 5, "rooms"), [])
        self.assertTrue(self.i.lexical("verified", 5, "logs"))

    def test_scope_fallback_and_authority(self):
        paths = [
            "02_Projects/test.md",
            "02_Projects/History/test.md",
            "90_Logs/WebChats/example.md",
            "Palace/test.md",
        ]
        for p in paths:
            self.i.index_note(p, "test", p.split("/")[0], [], [], "mind palace eval-harness-hybrid", "explicit")
        self.assertEqual("log", infer_authority(paths[1]))
        self.assertEqual(self.i.lexical("eval-harness-hybrid", 5, "projects")[0]["authority"], "distilled")
        with patch("core.hybrid.model", side_effect=ImportError):
            self.assertEqual([x["rel_path"] for x in self.i.search("mindpalace", 5, "rooms")], paths[:1])
            self.assertEqual({x["rel_path"] for x in self.i.search("mindpalace", 5, "logs")}, set(paths[2:]))
        self.assertFalse(self.i.lexical("mind palace", 5, "invalid"))
        self.assertFalse(self.i.lexical("!*", 5, "all"))
        with self.assertRaises(ValueError):
            self.v.upsert_room_note(paths[1], "oops")

    def test_noop_and_interrupted_reindex(self):
        self.i.index_note("02_Projects/original.md", "original", "02_Projects", [], [], "orchard")
        with self.i.get_connection() as db:
            first = tuple(db.execute("SELECT rowid,updated_at FROM notes").fetchone())
        self.i.index_note("02_Projects/original.md", "original", "02_Projects", [], [], "orchard")
        with self.i.get_connection() as db:
            self.assertEqual(tuple(db.execute("SELECT rowid,updated_at FROM notes").fetchone()), first)
        for name in ["one", "two"]:
            (self.v.vault_path / "02_Projects" / (name + ".md")).write_text("newword", encoding="utf-8")
        with patch.object(self.v, "read_note", side_effect=["newword", OSError("simulated")]), self.assertRaises(OSError):
            self.i.reindex_vault(self.v)
        self.assertTrue(self.i.lexical("orchard"))
        self.assertFalse(self.i.lexical("newword"))
        self.assertEqual(self.i.reindex_vault(self.v), 2)
        self.assertFalse(self.i.lexical("orchard"))
        self.assertEqual(len(self.i.lexical("newword")), 2)

    def test_nightly_offline_and_acknowledgement(self):
        self.source("guard", [("userMessage", REVIEW_PREFIX, None)], "Guardian review")
        self.source("live", [("userMessage", "Mind palace", None), ("agentMessage", "Fixed summary", "final_answer")])
        self.ag("gem", ["[project: obsidian_memory]\nFact: source = local"])
        with (
            patch.object(run_distiller, "MemoryIndexer", return_value=self.i),
            patch.object(run_distiller, "load_config", return_value=self.config),
            patch.object(run_distiller, "LOG_FILE", self.root / "night.log"),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
        ):
            self.assertEqual(run_distiller.run_distillation()["pending"], 2)
            self.assertEqual(run_distiller.run_distillation()["pending"], 2)
        self.assertNotIn("Fixed summary", (self.root / "night.log").read_text(encoding="utf-8"))
        self.assertFalse(list((self.v.vault_path / "02_Projects").glob("*.md")))
        self.assertIsNone(self.i.get_sync_record("guard"))
        MemoryCompressor(self.v, self.i, self.config).run_compression(force=True)
        pending = self.d.get_pending_sessions(self.v)
        self.assertEqual(len(pending), 2)
        self.assertTrue(all("#T" in r["excerpt"] for r in pending))
        self.assertEqual(self.d.mark_distilled(["live"]), 1)
        self.assertEqual([p["conversation_id"] for p in self.d.get_pending_sessions(self.v)], ["gem"])
        self.assertTrue(self.i.get_sync_record("live"))
        self.assertIn("Fixed summary", read_history(self.i, "obsidian_memory"))

    def test_stale_sync_rejected(self):
        self.i.record_sync("a", 20, "new.md")
        self.i.record_sync("a", 10, "old.md")
        self.assertEqual(self.i.get_sync_record("a")["rel_path"], "new.md")

    def conversation(self, cid, request, answer):
        data = self.source(cid, [("userMessage", request, None), ("agentMessage", answer, "final_answer")])
        self.assertTrue(ingest(self.i, self.v, data, "codex", config=self.config))

    def preview(self):
        return analyze(self.i, self.d, self.v, self.config)

    def test_duplicates_preserve_one_and_requeue_when_extended(self):
        request = "Review the following project run and identify outstanding issues. " * 3
        for cid in ("copy2", "copy1", "copy3"):
            self.conversation(cid, request, "The review is complete.")
        stages = self.preview()
        self.assertEqual(counts(stages)["duplicate"], 2)
        self.assertFalse(self.d.get_distilled_map())
        self.assertEqual(set(acknowledge(self.i, self.v, self.config, stages)), {"copy2", "copy3"})
        self.assertFalse(acknowledge(self.i, self.v, self.config, stages))
        self.assertEqual([r["cid"] for r in self.preview()], ["copy1"])
        self.db.execute(
            "INSERT INTO thread_items VALUES(?,?,?,?)",
            ("copy2", "userMessage", json.dumps(dict(text="Decision: deployment = paused")), 1800000000000),
        )
        self.db.commit()
        data = self.parser.parse_session(dict(id="copy2", title="MindPalace"))
        ingest(self.i, self.v, data, "background", config=self.config)
        self.assertEqual({r["cid"] for r in self.preview()}, {"copy1", "copy2"})
        with self.i.get_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_actions WHERE peer='copy1'").fetchone()[0], 2)

    def test_equal_previews_different_sources(self):
        for cid in ("a", "b"):
            self.conversation(cid, "A" * 380 + cid, "Okay")
        self.assertEqual(counts(self.preview())["duplicate"], 0)
        self.assertEqual(run_review(self.i, self.d, self.v, self.config)["acknowledged"], 0)

    def test_probe_shape_and_no_extra_content(self):
        request = "/plan [project: localcheck_abcdef]\nFact: codex_local_probe = CODEX-1234567890ab"
        answer = "ACK CODEX-1234567890ab"
        self.conversation("valid", request, answer)
        self.conversation("wrong", request, "ACK CODEX-000000000000")
        self.conversation("extra", request + "\nAlso please update the notebook.", answer)
        self.conversation("ordinary", "Run this test", answer)
        with (
            patch.object(run_distiller, "MemoryIndexer", return_value=self.i),
            patch.object(run_distiller, "load_config", return_value=self.config),
            patch.object(run_distiller, "LOG_FILE", self.root / "night.log"),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
        ):
            self.assertEqual(run_distiller.run_distillation(dry_run=True)["counts"]["probe"], 1)
            self.assertFalse(self.d.get_distilled_map())
            self.assertEqual(run_distiller.run_distillation(review_only=True)["acknowledged"], 1)
            self.assertEqual(run_distiller.run_distillation(review_only=True)["acknowledged"], 0)
        self.assertEqual(self.d.get_distilled_map(), {"valid": 2})
        self.assertNotIn("CODEX-1234567890ab", (self.root / "night.log").read_text(encoding="utf-8"))

    def test_missing_native_source_cannot_acknowledge(self):
        self.conversation("a", "[project: localcheck_abcdef]\nFact: codex_local_probe = CODEX-abcdef012345", "ACK CODEX-abcdef012345")
        items = self.preview()
        self.assertEqual(items[0]["category"], "probe")
        self.db.execute("DELETE FROM thread_items WHERE thread_id='a'")
        self.db.commit()
        self.assertFalse(acknowledge(self.i, self.v, self.config, items))
        self.assertEqual(self.preview()[0]["category"], "check")

    def test_optimistic_review_races(self):
        for cid in ("keep", "stale", "paused"):
            self.conversation(cid, "Project verification " * 10, "Here are the results.")
        decisions = self.preview()
        self.assertEqual(counts(decisions)["duplicate"], 2)
        self.i.record_sync("stale", 50, self.i.get_sync_record("stale")["rel_path"])
        with closing(sqlite3.connect(self.i.db_path + ".journal.sqlite")) as j, j:
            j.execute("INSERT INTO paused VALUES ('paused')")
        self.assertFalse(acknowledge(self.i, self.v, self.config, decisions))
        self.assertNotIn("paused", [r["cid"] for r in self.preview()])
        self.assertFalse(self.d.get_distilled_map())

    def test_exception_view_and_manual_review_untouched(self):
        self.conversation("pref", "I prefer offline processing", "Understood")
        self.conversation("context", "Can you find my request?", "Resolved")
        self.conversation("fix", "Correction: fold2 = 4", "Okay")
        text = self.call("get_session_review")
        self.assertIn("2 flagged", text)
        self.assertIn("pref#T1", text)
        self.assertIn("fix#T1", text)
        self.assertNotIn("context#T", text)
        self.assertIn("context#T2", self.call("get_session_review", include_context=True))
        self.assertFalse(self.d.get_distilled_map())
        self.assertEqual(run_review(self.i, self.d, self.v, self.config)["acknowledged"], 0)
        self.assertFalse(self.d.get_distilled_map())

    def test_prior_canonical_and_changed_peer(self):
        for cid in ("other", "original"):
            self.conversation(cid, "Replay the current workflow. " * 8, "No changes.")
        self.d.mark_distilled([{"conversation_id": "original", "steps": 2, "notes": "manually checked"}])
        items = self.preview()
        self.assertEqual(items[0]["peer"], "original")
        self.db.execute(
            "UPDATE thread_items SET item_json=? WHERE thread_id='original' AND item_type='agentMessage'",
            (json.dumps(dict(text="Different")),),
        )
        self.db.commit()
        self.assertFalse(acknowledge(self.i, self.v, self.config, items))
        self.assertEqual(self.d.get_distilled_map(), {"original": 2})

    def test_explicit_key_comparison_does_not_edit_room(self):
        p = self.v.vault_path / "02_Projects/obsidian_memory.md"
        p.write_text("# Memory\nFact: threshold = 2\n", encoding="utf-8")
        original = p.read_bytes()
        self.conversation("a", "Correction: threshold = 3", "Acknowledged")
        self.conversation("b", "Fact: threshold = 2", "Acknowledged")
        review = self.call("get_session_review")
        self.assertIn("conflicting value", review)
        self.assertIn("matching value", review)
        self.assertEqual(run_review(self.i, self.d, self.v, self.config)["acknowledged"], 0)
        self.assertEqual(p.read_bytes(), original)

    def test_antigravity_exact_ack_probe(self):
        cid = "ag_probe"
        request = "/plan [project: localcheck_abcdef]\nFact: agy_local_probe = AGY-0123456789ab"
        f = self.root / "brain" / cid / ".system_generated/logs/transcript.jsonl"
        f.parent.mkdir(parents=True)
        f.write_text(
            "\n".join(
                json.dumps(dict(type=k, content=t, created_at="2026-12-30T10:00:00Z"))
                for k, t in [("USER_INPUT", request), ("PLANNER_RESPONSE", "ACK AGY-0123456789ab")]
            ),
            encoding="utf-8",
        )
        data = AntigravityParser(self.root).parse_session(dict(id=cid, transcript_path=str(f)))
        ingest(self.i, self.v, data, "background", config=self.config)
        self.assertEqual(run_review(self.i, self.d, self.v, self.config)["acknowledged"], 1)
        self.assertEqual(self.d.get_distilled_map(), {cid: 2})

    def test_workspace_routing_and_no_other_history_clutter(self):
        (self.v.vault_path / "02_Projects/eval_harness.md").write_text(
            '---\ntitle: "Eval Harness"\nworkspaces:\n  - "my-eval-harness"\n---\n# Eval Harness\n',
            encoding="utf-8",
        )
        ws_data = self.ag("ws_chat", ["continue the task after the review"], title="Continue work")
        ws_data["workspace"] = "file:///workspace/projects/my-eval-harness"
        self.assertEqual(project_for(ws_data, vault=self.v), "eval_harness")
        ingest(self.i, self.v, ws_data, "antigravity", config=self.config)
        self.assertTrue((self.v.vault_path / "02_Projects/History/eval_harness.md").exists())

        unassigned = self.ag("misc_chat", ["fix my local audio driver settings"], title="Audio settings")
        ingest(self.i, self.v, unassigned, "antigravity", config=self.config)
        self.assertFalse(list((self.v.vault_path / "02_Projects/History").glob("other_*.md")))
        self.assertTrue((self.v.vault_path / "90_Logs/Turns/misc_chat.md").exists())

    def test_codex_state_sqlite_workspace_and_guardian_filter(self):
        (self.v.vault_path / "02_Projects/payment_service.md").write_text(
            '---\ntitle: "Payment Service"\nworkspaces:\n  - "payment-svc"\n---\n# Payment Service\n',
            encoding="utf-8",
        )
        st = sqlite3.connect(self.root / "state_5.sqlite")
        self.addCleanup(st.close)
        st.execute("CREATE TABLE threads(id TEXT, cwd TEXT, title TEXT, source TEXT, thread_source TEXT)")
        st.execute(
            "INSERT INTO threads VALUES(?,?,?,?,?)",
            ("g_sub", r"\\?\D:\repos\payment-svc", "Approval check", '{"subagent":{"other":"guardian"}}', "guardian_review"),
        )
        st.execute(
            "INSERT INTO threads VALUES(?,?,?,?,?)",
            ("real_svc", r"\\?\D:\repos\payment-svc", "Audit ledger", "vscode", "user"),
        )
        st.commit()

        self.assertIsNone(self.source("g_sub", [("userMessage", '{"outcome":"allow"}', None)], "Approval check"))
        parsed = self.source("real_svc", [("userMessage", "check settlement retry", None)], "Audit ledger")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["workspace"], r"D:\repos\payment-svc")
        self.assertEqual(project_for(parsed, vault=self.v), "payment_service")
        self.assertNotIn("g_sub", {s["id"] for s in self.parser.list_sessions()})

    def test_stemmed_bm25_and_acronym_preservation(self):
        self.i.index_note(
            "02_Projects/cloud_k8s_architecture.md",
            "Cloud Architecture",
            "02_Projects",
            ["distilled"],
            ["cloud_k8s_architecture"],
            "18-slide presentation deck with AWS multi-AZ architecture details.",
            "distilled",
        )
        self.i.index_note(
            "02_Projects/biosignal_fatigue.md",
            "Biosignal Classifier",
            "02_Projects",
            ["distilled"],
            ["biosignal_fatigue"],
            "Passive-BCI EEG states: alert, distracted, drowsy.",
            "distilled",
        )
        aws_hits = self.i.lexical("AWS presentation slides", 5, "projects")
        self.assertEqual(aws_hits[0]["rel_path"], "02_Projects/cloud_k8s_architecture.md")
        eeg_hits = self.i.lexical("detecting drowsiness from brain signals", 5, "projects")
        self.assertEqual(eeg_hits[0]["rel_path"], "02_Projects/biosignal_fatigue.md")

    def test_stats_and_list_notes_exclude_internal_guardian(self):
        (self.v.vault_path / "90_Logs/Sessions/2026-12-30 - [Codex] Guardian review.md").write_text(
            '---\nid: "g1"\nagent: "codex"\ntitle: "Guardian review"\n---\ninternal\n', encoding="utf-8"
        )
        (self.v.vault_path / "90_Logs/Sessions/2026-12-30 - [Codex] Real work.md").write_text(
            '---\nid: "c1"\nagent: "codex"\ntitle: "Real work"\n---\npublic\n', encoding="utf-8"
        )
        (self.v.vault_path / "02_Projects/History").mkdir(parents=True, exist_ok=True)
        (self.v.vault_path / "02_Projects/History/obsidian_memory.md").write_text("# History\n", encoding="utf-8")

        stats = self.v.get_stats()
        self.assertEqual(stats["conversations"], 1)
        self.assertEqual(stats["codex_conversations"], 1)
        ui_notes = self.v.list_notes(include_internal=False)
        ui_paths = {n["rel_path"]: n["folder"] for n in ui_notes}
        self.assertNotIn("90_Logs/Sessions/2026-12-30 - [Codex] Guardian review.md", ui_paths)
        self.assertEqual(ui_paths["02_Projects/History/obsidian_memory.md"], "02_Projects/History")

    def test_synthetic_benchmark_and_starter_vault_installer(self):
        with patch("core.hybrid.model", side_effect=ImportError):
            metrics = benchmark_memory.run_synthetic()
        self.assertEqual(metrics["bm25"]["recall5"], 1.0)
        self.assertEqual(metrics["bm25"]["mrr5"], 1.0)
        self.assertEqual(metrics["hybrid"]["recall5"], 1.0)
        self.assertEqual(metrics["hybrid"]["backend_queries"], {"minilm": 0, "bm25_fallback": 14})

        starter_target = self.root / "starter_vault"
        install.init_vault(starter_target)
        self.assertTrue((starter_target / "00_Map.md").is_file())
        self.assertTrue((starter_target / "01_Explicit_Rules/agent_protocols.md").is_file())
        self.assertTrue((starter_target / "02_Projects/example_service.md").is_file())


    def test_installer_preserves_unreadable_settings(self):
        for filename, installer in (("config.json", install.install_antigravity),
                                    ("hooks.json", install.install_codex)):
            target = self.root / filename.split(".")[0]
            target.mkdir()
            existing = target / filename
            for payload in ('{"unfinished":', '[]'):
                existing.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError):
                    installer(target, self.root / "destination", sys.executable)
                self.assertEqual(existing.read_text(encoding="utf-8"), payload)
                self.assertEqual(list(target.iterdir()), [existing])

    def test_installer_preserves_unrelated_hooks(self):
        target = self.root / "codex"
        target.mkdir()
        settings = target / "hooks.json"
        existing = {"hooks": [{"type": "command", "command": "demo"}]}
        settings.write_text(json.dumps({"hooks": {"Stop": [existing]}}), encoding="utf-8")
        for _ in range(2):
            install.install_codex(target, self.root / "plugin", sys.executable)
        hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["Stop"]
        self.assertEqual(len(hooks), 2)
        self.assertEqual(hooks[1], existing)


if __name__ == "__main__":
    unittest.main()
