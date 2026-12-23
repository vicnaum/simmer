import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

import search_index
import transcript


CLAUDE = "01000000-0000-0000-0000-000000000001"
FORK = "01000000-0000-0000-0000-000000000002"
CODEX = "01000000-0000-0000-0000-000000000003"
CHILD = "01000000-0000-0000-0000-000000000004"
TS = "2026-12-13T19:00:00Z"


def claude(text, kind="user", **extra):
    return {"type": kind, "timestamp": TS, "promptSource": "typed",
            "message": {"content": [{"type": "text", "text": text}]}, **extra}


def codex(text, role="user"):
    return {"type": "response_item", "timestamp": TS, "payload": {
        "type": "message", "role": role,
        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
    }}


def jsonl(*records):
    return b"".join(json.dumps(record, ensure_ascii=False).encode() + b"\n" for record in records)


class SearchIndexTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.claude = home / "claude"
        self.codex = home / "codex"
        self.sess = home / "sess"
        self.project = self.claude / "projects" / "example"
        self.project.mkdir(parents=True)
        self.rollouts = self.codex / "sessions" / "2026" / "12" / "13"
        self.rollouts.mkdir(parents=True)
        topo = patch.object(search_index, "_topology", return_value=(
            {FORK: CLAUDE}, {CLAUDE: {"birth": 1}, FORK: {"birth": 2}}, set(),
        ))
        self.topology = topo.start()
        self.addCleanup(topo.stop)
        self.service = search_index.SearchService(self.sess)

    def update(self):
        search_index.update(self.claude, self.codex, self.sess)

    def find(self, query):
        return self.service.search(query, "text", 30)["results"]

    def rollout(self, sid=CODEX):
        return self.rollouts / f"rollout-2026-12-13T19-00-00-{sid}.jsonl"

    def test_only_spoken_text_with_unicode_prefixes_and_plain_highlights(self):
        source = self.project / f"{CLAUDE}.jsonl"
        automatic = "[agent-chat keepalive] excludedkeepalive"
        source.write_bytes(jsonl(
            claude("Zażółć gęślą русский. <i>literal</i>"),
            claude("assistantword <system-reminder>excludedhook</system-reminder> " + "Ab123" * 50,
                   "assistant"),
            claude("excludedside", "assistant", isSidechain=True),
            claude("excludedmeta", isMeta=True),
            claude(automatic),
            {"type": "user", "message": {"content": "excludeduntyped"}},
            {"type": "assistant", "message": {"content": [
                {"type": "thinking", "thinking": "excludedthinking"},
                {"type": "tool_use", "input": {"query": "excludedtool"}},
            ]}},
            {"type": "user", "promptSource": "typed", "message": {"content": [
                {"type": "tool_result", "content": "excludedresult"},
            ]}},
            {"type": "attachment", "attachment": {
                "type": "queued_command", "humanTurn": True, "prompt": "midturnphrase",
            }},
        ))
        self.update()
        hit, = self.find('"zazo*" РУСС-🙂')
        self.assertEqual((hit["key"], hit["sid"], hit["pos"], hit["who"]), (CLAUDE, CLAUDE, 0, "user"))
        self.assertIn({"t": "Zażółć", "hit": True}, hit["snippet"])
        self.assertIn("<i>literal</i>", "".join(part["t"] for part in hit["snippet"]))
        self.assertEqual(self.find("assistantwo")[0]["who"], "assistant")
        self.assertEqual(self.find("midturnph")[0]["who"], "user")
        for query in ("excluded", "Ab123", "* - [ ] 🙂", '" OR *'):
            self.assertEqual(self.find(query), [], query)

    def test_incremental_partial_line_and_replacement_shrink_deletion(self):
        source = self.project / f"{CLAUDE}.jsonl"
        first, second = jsonl(claude("firstword")), jsonl(claude("secondword"))
        source.write_bytes(first + second[:20])
        self.update()
        self.assertEqual(self.find("secondw"), [])
        with source.open("ab") as stream:
            stream.write(second[20:])
        with patch.object(search_index, "_ingest", wraps=search_index._ingest) as ingest:
            self.update()
            self.assertEqual(ingest.call_args.args[-2], len(first))
        self.assertEqual(self.find("secondw")[0]["pos"], len(first))
        with patch.object(search_index, "_ingest", wraps=search_index._ingest) as ingest:
            self.update()
            ingest.assert_not_called()

        replacement = source.with_suffix(".replacement")
        replacement.write_bytes(jsonl(claude("replacementword " * 30)))
        replacement.replace(source)
        self.update()
        self.assertEqual(self.find("firstw"), [])
        self.assertTrue(self.find("replacementwo"))
        source.write_bytes(jsonl(claude("newsmallword")))
        self.update()
        self.assertEqual(self.find("replacementwo"), [])
        self.assertTrue(self.find("newsmallw"))
        source.unlink()
        self.update()
        self.assertEqual(self.find("newsmallw"), [])

    def test_copy_goes_to_newest_member_but_stripped_messages_still_open(self):
        source = self.project / f"{CLAUDE}.jsonl"
        fork = self.project / f"{FORK}.jsonl"
        shared = claude("topic shared")
        source.write_bytes(jsonl(shared, claude("topic stripped unique")))
        prefix = jsonl({"type": "system", "subtype": "note"})
        fork.write_bytes(prefix + jsonl({**shared, "uuid": "changed-by-fork"}))
        self.update()

        hit, = self.find("topic shar")
        self.assertEqual((hit["key"], hit["sid"], hit["pos"], hit["more"]),
                         (CLAUDE, FORK, len(prefix), 0))
        hit, = self.find("topic stripped")
        self.assertEqual((hit["key"], hit["sid"]), (CLAUDE, CLAUDE))
        self.assertEqual(self.find("topic")[0]["more"], 1)
        fork.unlink()
        self.update()
        self.assertEqual(self.find("topic shar")[0]["sid"], CLAUDE)

    def test_interrupted_scan_resumes_at_last_committed_record(self):
        source = self.project / f"{CLAUDE}.jsonl"
        first = jsonl(claude("checkpointalpha"))
        source.write_bytes(first + jsonl(claude("checkpointbeta")))
        add_message = search_index._add_message

        def interrupt_after_checkpoint(*args):
            if args[3] == len(first):
                raise RuntimeError("interrupted")
            add_message(*args)

        with patch.object(search_index, "BATCH_BYTES", 1), patch.object(
                search_index, "_add_message", side_effect=interrupt_after_checkpoint):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.update()
        self.assertTrue(self.find("checkpointalpha"))
        self.assertFalse(self.find("checkpointbeta"))
        self.assertEqual(self.service.search("", "text", 30)["indexing"], {"done": 0, "total": 1})
        with patch.object(search_index, "_ingest", wraps=search_index._ingest) as ingest:
            self.update()
            self.assertEqual(ingest.call_args.args[-2], len(first))
        self.assertEqual(self.find("checkpoint")[0]["more"], 1)

    def test_codex_search_jumps_and_paginates_with_byte_offsets(self):
        path = self.rollout()
        prefix = jsonl({"type": "session_meta", "payload": {"source": "vscode"}},
                       codex("first prompt"), codex("opening answer", "assistant"))
        path.write_bytes(prefix + jsonl(
            codex("direct target", "assistant"),
            codex("next conversation"),
            codex("confidential instruction", "developer"),
            {"type": "event_msg", "payload": {"type": "user_message", "message": "redundantevent"}},
            codex("<environment_context>excludedcontext"),
            codex("last answer", "assistant"),
        ))
        self.rollout(CHILD).write_bytes(jsonl(
            {"type": "session_meta", "payload": {"source": {"subagent": {"thread_spawn": {}}}}},
            codex("excludedchild", "assistant"),
        ))
        self.update()
        hit, = self.find("direct targ")
        sid = "codex:" + CODEX
        self.assertEqual((hit["sid"], hit["pos"]), (sid, len(prefix)))
        for text in ("excluded", "redundantevent", "confidential"):
            self.assertEqual(self.find(text), [])
        source = self.service.source(sid)
        win = transcript.read_search_window(path, hit["pos"], limit=2, codex=True, source=source)
        self.assertEqual([row["text"] for row in win["rows"]], ["opening answer", "direct target"])
        self.assertFalse(win["at_latest"])
        earlier = transcript.read_search_window(path, hit["pos"], before=win["start"],
                                                limit=2, codex=True, source=source)
        self.assertEqual([row["text"] for row in earlier["rows"]], ["first prompt"])
        self.assertEqual(earlier["start"], 0)
        later = transcript.read_search_window(path, hit["pos"], after=win["end"],
                                              limit=3, codex=True, source=source)
        self.assertEqual([row["text"] for row in later["rows"]], ["next conversation", "last answer"])
        self.assertTrue(later["at_latest"])

    @unittest.skipIf(transcript.zstd is None, "compressed rollouts require the zstd module")
    def test_compressed_codex_uses_uncompressed_offsets(self):
        path = self.rollout().with_suffix(".jsonl.zst")
        prefix = jsonl(codex("compressed prompt"))
        path.write_bytes(transcript.zstd.compress(prefix + jsonl(codex("compressed answer", "assistant"))))
        self.update()
        hit, = self.find("compressed ans")
        self.assertEqual(hit["pos"], len(prefix))
        window = transcript.read_search_window(path, hit["pos"], codex=True, source=self.service.source(hit["sid"]))
        self.assertEqual(window["rows"][-1]["text"], "compressed answer")
        self.assertTrue(window["at_latest"])

    def test_empty_corrupt_and_rebuilt_index(self):
        self.assertEqual(self.find("look"), [])
        self.sess.mkdir()
        self.service.path.write_bytes(b"bad sqlite")
        self.assertEqual(self.find("look"), [])
        self.assertTrue(self.service.rebuild.is_set())
        (self.project / f"{CLAUDE}.jsonl").write_bytes(jsonl(claude("lookhere")))
        self.update()
        self.assertEqual(len(self.find("look")), 1)

    def test_semantic_line_ranges_use_indexed_speech_and_deduplicate_copies(self):
        source = self.project / f"{CLAUDE}.jsonl"
        fork = self.project / f"{FORK}.jsonl"
        prefix = jsonl({"type": "system"})
        msg = jsonl(claude("the actual message"))
        source.write_bytes(prefix + msg)
        fork.write_bytes(prefix + prefix + msg)
        self.update()
        output = (f'1. [project, 2026-12-13] - 78% match\n   "example"\n'
                  f'   Lines 1-2 in {source} (2KB, 2 lines)\n\n'
                  f'2. [project, 2026-12-13] - 76% match\n   "copy"\n'
                  f'   Lines 1-3 in {fork} (2KB, 3 lines)\n')
        with closing(search_index.reader(self.service.path)) as conn:
            hit, = search_index._meaning_results(conn, output, 30)
        self.assertEqual((hit["key"], hit["sid"], hit["pos"], hit["more"]),
                         (CLAUDE, FORK, len(prefix) * 2, 0))
        self.assertEqual(hit["snippet"], [{"t": "the actual message", "hit": False}])


if __name__ == "__main__":
    unittest.main()
