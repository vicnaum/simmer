"""Questions to the user: finding the blocks, and what the store makes of them across rewinds, slims and sends."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import actions
import ask_blocks
import asks
import attention
import codex_bridge
import events
import outbox
import server
import transcript

DB = '<ask id="db">\nWhich database?\n- Postgres: costs more\n- SQLite: one file\n</ask>'


def found(text):
    return [p for p in ask_blocks.parts(text) or () if isinstance(p, dict)]


class BlockTest(unittest.TestCase):
    def test_question_options_and_text_around(self):
        parts = ask_blocks.parts(f"Before.\n\n{DB}\n\nAfter.\n<ask id=\"old\" done/>")
        self.assertEqual(parts[0], "Before.\n\n")
        self.assertEqual(parts[1], {"id": "db", "question": "Which database?", "options": [
            {"label": "Postgres", "note": "costs more"}, {"label": "SQLite", "note": "one file"}]})
        self.assertEqual(parts[2].strip(), "After.")
        self.assertEqual(parts[3], {"id": "old", "done": True})

    def test_other_kinds_preserve_markdown_and_respect_boundaries(self):
        for kind in ("todo", "decision"):
            body = "Sign in.\n- Open https://example.com/login\n- Click Continue"
            block = f'<{kind} id="db">{body}</{kind}>'
            self.assertEqual(found(block), [dict(kind=kind, id="db", question=body, options=[])])
            self.assertEqual(found(f'<{kind} id="db" done/>'), [dict(kind=kind, id="db", done=True)])
            for ignored in (f"Before {block}", f"```\n{block}\n```", block.replace("db", "short-kebab-id"),
                            block.replace(f"</{kind}>", "</ask>")):
                self.assertEqual(found(ignored), [])
            self.assertEqual(found(block.split("</")[0] + "\n" + DB), found(DB))

    def test_report_state_and_code(self):
        for state, expected in (("", "changed"), ("broken", "changed"), ("blocked", "blocked"), ("finished", "finished")):
            attr = f' state="{state}"' if state else ""
            block = f'<report id="build"{attr}>Build ready.\n- Checked twice</report>'
            self.assertEqual(found(block), [dict(kind="report", id="build", state=expected,
                                                 question="Build ready.\n- Checked twice", options=[])])
            self.assertFalse(found(f"```\n{block}\n```"))
        self.assertFalse(found('<report id="build" done/>'))

    def test_shapes_agents_write(self):
        self.assertEqual(found('<ask id="a">Where is it?</ask>')[0]["options"], [])
        self.assertEqual([o["label"] for o in found(
            '<ask id="a">\nQ?\n\n1. **Yes:** now\n   and here\n2. **No**: later\n- Neither\n</ask>')[0]["options"]],
            ["Yes", "No", "Neither"])
        self.assertEqual(found('<ask id="a">\n- Is this it?\n</ask>')[0]["question"], "- Is this it?")
        self.assertEqual(found('Settled, thanks. <ask id="a" done/>'), [{"id": "a", "done": True}])
        self.assertEqual(found('<ask id="a" done></ask>'), [{"id": "a", "done": True}])
        code = found('<ask id="a">\nRun `rm x`?\n```\n</ask>\n```\n- Yes\n</ask>')[0]
        self.assertIn("</ask>", code["question"])
        self.assertEqual(code["options"][0]["label"], "Yes")

    def test_talk_about_the_tag_is_not_a_question(self):
        for text in (
            f"```\n{DB}\n```", f"```html\n{DB}\n", f"~~~\n{DB}\n~~~", f"- like so:\n  ```\n{DB}\n  ```",
            f"````\n```\n{DB}\n```\n````",
            '`<ask id="db">Q?</ask>`', '`<ask id="db" done/>`', '``<ask id="db" done/>``',
            'Write <ask id="db"> and then </ask> around it.', 'The tag <ask id="db" done/> closes it.',
            '> <ask id="db">Q?</ask>', '<ask id="db">\nstill being written', '<ask id="db">\n</ask>',
            "    " + DB.replace("\n", "\n    "), '\t<ask id="db" done/>\n.', '<ask id="db">...</ask>', '<ask>Q?</ask>', "<asked id='db'>Q?</ask>",
            DB.replace("db", "short-kebab-id"), '<ask id="short-kebab-id" done/>',
        ):
            self.assertEqual(found(text), [], text)

    def test_an_unclosed_block_does_not_swallow_the_next(self):
        self.assertEqual([p["id"] for p in found('<ask id="a">\nQ?\n\n' + DB)], ["db"])

    def test_only_main_assistant_text_gets_parts(self):
        def row(kind="assistant", block="text", **extra):
            return {"type": kind, "message": {"content": [{"type": block, block: DB}]}, **extra}
        rows = transcript.rows_from_record(row(), 0)
        self.assertEqual(rows[0]["text"], DB)
        self.assertEqual(rows[0]["parts"][0]["id"], "db")
        self.assertNotIn("parts", transcript.rows_from_record(row(isSidechain=True), 0, sidechain=True)[0])
        for other in (row("user"), row(block="thinking"), row(isSidechain=True)):
            self.assertEqual(asks._blocks(json.dumps(other).encode(), 0), [])


class StoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for target, name, value in ((asks, "PATH", str(self.root / "asks.json")), (asks, "SEEN", str(self.root / "seen.json")),
                                    (asks, "_files", {}), (asks, "_merged", {}), (asks, "_store", (None, {})),
                                    (outbox, "OUTBOX", str(self.root / "outbox.json"))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.root / "asks.json").write_text('{"since": 0, "branches": {}}')
        self.clock = 1000

    def say(self, name, text, *, uuid=None, parent=None, kind="assistant", **extra):
        self.clock += 10
        ts = datetime.fromtimestamp(self.clock, timezone.utc).isoformat().replace("+00:00", "Z")
        uuid = uuid or f"u{self.clock}"
        record = {"type": kind, "uuid": uuid, "parentUuid": parent, "timestamp": ts,
                  "message": {"content": [{"type": "text", "text": text}]}, **extra}
        with open(self.root / f"{name}.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")
        return uuid

    def look(self, name, key="k", lineage="k", rewound_from=None, own_since=0):
        asks.collect([(key, lineage, name, str(self.root / f"{name}.jsonl"), rewound_from, own_since)])
        return {r["id"]: r for r in asks.rows().get(key, ())}

    def test_only_marked_codex_rollouts_go_to_card_collection(self):
        tid = "12345678-1111-4111-8111-111111111111"
        key = "codex:" + tid
        paths = {key: "managed.jsonl", "codex:" + tid[:-1] + "2": "other.jsonl", "codex:bad": "invalid.jsonl"}
        rows = [{"key": k} for k in paths]
        with patch.object(actions, "SESS", str(self.root)):
            self.assertEqual(list(server.codex_card_sources(rows, paths)), [])
            marker = Path(codex_bridge.card_marker(tid))
            marker.parent.mkdir()
            marker.touch()
            self.assertEqual(list(server.codex_card_sources(rows, paths)), [(key, key, key, paths[key], None, 0)])

    def test_codex_rule_only_for_managed_resumes(self):
        from hooks.sess_hook import ASK_RULE
        tid = "12345678-1111-4111-8111-111111111111"
        bridge = codex_bridge.Bridge()
        with (patch.object(actions, "SESS", str(self.root)),
              patch.object(bridge, "conn") as conn, patch.object(bridge, "models", return_value=[])):
            rpc = conn.return_value.request
            rpc.return_value = {"thread": {"id": tid, "cwd": str(self.root)}, "config": {}}
            bridge.reopen(tid)
            self.assertEqual(rpc.call_count, 1)
            self.assertNotIn("developerInstructions", rpc.call_args.args[1])
            bridge.start(str(self.root))
            self.assertEqual(rpc.call_args.args[1]["developerInstructions"], ASK_RULE)
            rpc.return_value["config"]["developer_instructions"] = "Project instructions"
            bridge.start(str(self.root))
            self.assertEqual(rpc.call_args_list[-2].args, ("config/read", {"cwd": str(self.root), "includeLayers": False}))
            self.assertEqual(rpc.call_args.args[1]["developerInstructions"], "Project instructions\n\n" + ASK_RULE)
            rpc.return_value["config"]["developer_instructions"] = "Updated"
            bridge.threads.clear()
            bridge.reopen(tid)
            self.assertEqual(rpc.call_args_list[-3].args[0], "thread/read")
            self.assertEqual(rpc.call_args.args[1]["developerInstructions"], "Updated\n\n" + ASK_RULE)
            rpc.side_effect = [RuntimeError("unavailable"), rpc.return_value]
            bridge.start(str(self.root))
            self.assertNotIn("developerInstructions", rpc.call_args.args[1])

    @unittest.skipIf(transcript.zstd is None, "requires stdlib zstd")
    def test_codex_compressed_rollout(self):
        path = self.root / "rollout.jsonl"
        raw = json.dumps(dict(type="response_item", timestamp="2026-01-01T00:00:00Z",
                              payload=dict(type="message", role="assistant", content=[dict(type="output_text", text=DB)])))
        Path(str(path) + ".zst").write_bytes(transcript.zstd.compress((raw + "\n").encode()))
        asks.collect([("k", "k", "codex:thread", str(path), None, 0)])
        self.assertEqual(asks.rows()["k"][0]["question"], "Which database?")

    def test_codex_rollout_to_card_and_back(self):
        sid = "codex:thread"
        path = self.root / "rollout.jsonl"
        def item(role, text):
            return json.dumps(dict(type="response_item", timestamp="2026-01-01T00:00:00Z",
                                   payload=dict(type="message", role=role, content=[dict(type="output_text", text=text)])))
        path.write_text(item("user", DB) + "\n" + item("developer", DB) + "\n" + item("assistant", DB))
        rows = [(sid, sid, sid, str(path), None, 0)]
        asks.collect(rows)
        self.assertNotIn(sid, asks.rows())
        with path.open("a") as f:
            f.write("\n")
        asks.collect(rows)
        self.assertEqual(asks.rows()[sid][0]["question"], "Which database?")
        display, _ = codex_bridge.rows_from_thread({"turns": [{"items": [{"type": "agentMessage", "text": DB}]}]})
        self.assertEqual(display[0]["parts"], ask_blocks.parts(DB))
        with (patch.object(server, "BRIDGE") as bridge, patch.object(server, "session_dialog", return_value=False)):
            bridge.send.return_value = {"submitted": True, "delivered": True}
            bridge.thread_with_turns.return_value = {"turns": []}
            code, result = server._api_send(dict(sid=sid, text="SQLite", client_id="a" * 32,
                asks={"key": sid, "answers": {"db": {"pick": "SQLite"}}}))
            self.assertEqual(code, 200, result)
            bridge.send.assert_called_once_with("thread", "SQLite", [])
        asks.collect(rows)
        self.assertEqual(asks.rows()[sid][0]["status"], "answered")

    def test_upgrade_scans_once_and_same_ids_do_not_collide(self):
        self.say("s", DB)
        self.look("s")
        asks.set_status("k", "db", "hidden")
        self.say("s", '<todo id="db">Sign in</todo>\n<decision id="db">Use SQL</decision>')
        path = str(self.root / "s.jsonl")
        old = asks._read(path)
        old["found"] = old["found"][:1]
        Path(asks.SEEN).write_text(json.dumps({path: old}))
        asks._files.clear()
        asks.load_seen()
        self.look("s")
        def cards():
            return {r.get("kind", "ask"): r for r in asks.rows()["k"]}
        self.assertEqual({k: r["status"] for k, r in cards().items()}, {"ask": "hidden", "todo": "open", "decision": "done"})
        self.assertEqual({r["id"] for r in cards().values()}, {"db"})
        asks.set_status("k", "decision:db", "open")
        self.assertEqual(cards()["decision"]["status"], "open")
        self.say("s", '<todo id="db">Register</todo>\n<todo id="db" done/>')
        self.look("s")
        self.assertEqual(cards()["todo"]["question"], "Register")
        self.assertEqual(cards()["todo"]["status"], "done")
        asks.answered({"key": "k", "answers": {"decision:db": {"text": "Why?"}}}, "missing")
        self.assertEqual(cards()["decision"]["status"], "open")
        self.assertEqual(cards()["decision"]["answer"], {"text": "Why?"})
        self.assertEqual(cards()["ask"]["status"], "hidden")

    def test_decision_expires_even_without_new_text(self):
        self.say("s", '<decision id="a">Use SQL</decision>')
        with patch.object(asks.time, "time", return_value=self.clock + 3 * 86400):
            self.assertEqual(self.look("s")["a"]["status"], "open")
        self.assertEqual(asks.rows()["k"][0]["status"], "done")

    def test_report_repeated_after_seen_is_new_and_stale_seen_is_ignored(self):
        self.clock = 2000000000
        block = '<report id="build" state="blocked">Waiting.</report>'
        self.say("s", block)
        first = self.look("s")["build"]
        self.assertEqual(first["state"], "blocked")
        asks.set_status("k", "report:build", "done", first["ts"])
        self.assertEqual(self.look("s")["build"]["status"], "done")
        self.say("s", block)
        self.look("s")
        asks.set_status("k", "report:build", "done", first["ts"])
        asks.answered({"key": "k", "answers": {"report:build": {"report_ts": first["ts"], "text": "OK"}}}, "late")
        self.assertEqual(self.look("s")["build"]["status"], "open")
        self.say("s", block.replace("blocked", "finished"))
        self.assertEqual(self.look("s")["build"]["state"], "finished")
        with patch.object(asks.time, "time", return_value=self.clock + 3 * 86400 + 1):
            self.assertEqual(self.look("s")["build"]["status"], "done")

    def test_turn_attribution_and_rule_proof(self):
        path = str(self.root / "s.jsonl")
        parent = None
        def append(text, **extra):
            nonlocal parent
            parent = self.say("s", text, parent=parent, **extra)
        def update():
            return asks.collect([("k", "k", "s", path, None, 0)]).get("k")
        def hook(rule):
            stdout = json.dumps(dict(hookSpecificOutput=dict(hookEventName="SessionStart", additionalContext=rule)))
            append("", kind="attachment", attachment=dict(type="hook_success", hookEvent="SessionStart",
                                                                  command="python sess_hook.py", stdout=stdout))
        def stop(reason="end_turn"):
            append("", message=dict(stop_reason=reason, content=[]))
        append(attention.RULE)
        self.assertIsNone(update())
        hook(attention.RULE)
        rule = self.clock
        append("Check the build", kind="user", origin={"kind": "human"}, promptSource="typed")
        stop("tool_use")
        self.assertEqual(update(), dict(rule=rule, answer=0, work=0))
        append("Mail", kind="user", origin={"kind": "peer"}, turnOrigin="peer", promptSource="system")
        stop()
        answer = self.clock
        append("Mail", kind="user", origin={"kind": "peer"}, turnOrigin="peer", promptSource="system")
        stop()
        self.assertEqual(update(), dict(rule=rule, answer=answer, work=self.clock))
        append("", kind="attachment", attachment=dict(type="queued_command", humanTurn=True, prompt="Try again"))
        stop()
        self.assertEqual(update()["answer"], self.clock)
        hook("older rule")
        self.assertIsNone(update())

    def test_queued_input_before_rule_and_automated_turns(self):
        path = str(self.root / "s.jsonl")
        first = self.say("s", "Start", kind="user", turnOrigin="human")
        self.look("s")
        marker = self.say("s", "", kind="attachment", parent=first,
                          attachment=dict(type="hook_additional_context", hookEvent="SessionStart",
                                          content=[attention.RULE]))
        reply = self.say("s", "", parent=marker, message=dict(stop_reason="end_turn", content=[]))
        answered = self.clock
        ping = self.say("s", "[agent-chat keepalive] check", parent=reply, kind="user",
                        promptSource="typed", turnOrigin="human", origin={"kind": "human"})
        self.say("s", "", parent=ping, message=dict(stop_reason="end_turn", content=[]))
        self.assertEqual(asks._read(path)["attention"], dict(rule=answered - 10, answer=answered, work=self.clock))
        self.assertEqual(attention.event(dict(type="user", origin={"kind": "task-notification"},
                                               promptSource="system", message={"content": "Finished"})), "task")
        self.assertIsNone(attention.event(dict(type="assistant", isSidechain=True, message={"stop_reason": "end_turn"})))

    def test_task_turns_after_answer_until_mail(self):
        path = str(self.root / "s.jsonl")
        parent = None
        def append(text="", **extra):
            nonlocal parent
            parent = self.say("s", text, parent=parent, **extra)
        def human():
            append("Run both builds", kind="user", promptSource="typed", turnOrigin="human")
        def task():
            append("Build complete", kind="user", origin={"kind": "task-notification"},
                   turnOrigin="task_notification", promptSource="system", isMeta=True)
        def peer(text):
            append("Another Claude session sent a message: " + text, kind="user", origin={"kind": "peer"},
                   turnOrigin="peer", promptSource="system")
        def finish(glows):
            append(message=dict(stop_reason="end_turn", content=[]))
            info = asks._read(path)["attention"]
            self.assertEqual(info["work"], self.clock)
            self.assertEqual(info["answer"] == self.clock, glows)
        append(kind="attachment", attachment=dict(type="hook_additional_context", hookEvent="SessionStart",
                                                  content=[attention.RULE]))
        human()
        finish(True)
        task()
        finish(True)
        task()
        finish(True)
        peer("[agent-chat keepalive] check")
        finish(False)
        peer("watchdog: check")
        finish(False)
        task()
        finish(True)
        peer("Review ready")
        finish(False)
        task()
        finish(False)
        human()
        task()
        peer("More mail")
        finish(True)
        task()
        finish(False)
        human()
        finish(True)
        task()
        finish(True)
        append(kind="attachment", attachment=dict(type="queued_command", origin={"kind": "peer"}, prompt="Mail"))
        task()
        finish(False)

    def test_mail_before_first_rule_still_counts(self):
        first = self.say("s", "Build", kind="user", promptSource="typed")
        mail = self.say("s", "Update", kind="user", parent=first, turnOrigin="peer")
        end = self.say("s", "", parent=mail, message=dict(stop_reason="end_turn"))
        hook = self.say("s", "", parent=end, kind="attachment",
                        attachment=dict(type="hook_additional_context", hookEvent="SessionStart", content=[attention.RULE]))
        task = self.say("s", "", parent=hook, kind="user", turnOrigin="task_notification")
        self.say("s", "", parent=task, message=dict(stop_reason="end_turn"))
        info = asks._read(str(self.root / "s.jsonl"))["attention"]
        self.assertEqual((info["work"], info["answer"]), (self.clock, 0))

    def test_same_id_updates_and_done_closes(self):
        self.say("s", DB)
        self.assertEqual(self.look("s")["db"]["status"], "open")
        self.say("s", DB.replace("Which", "What"))
        self.say("s", '<ask id="path">Where?</ask>')
        rows = self.look("s")
        self.assertEqual((list(rows), rows["db"]["question"]), (["db", "path"], "What database?"))
        self.say("s", 'Good.\n<ask id="db" done/>')
        self.assertEqual([r["status"] for r in self.look("s").values()], ["done", "open"])

    def test_settled_opens_again_only_when_its_text_changed_later(self):
        self.say("s", DB)
        self.look("s")
        with patch.object(asks.time, "time", return_value=self.clock + 5):
            asks.set_status("k", "db", "notneeded")
        self.say("s", DB)
        self.assertEqual(self.look("s")["db"]["status"], "notneeded")
        self.say("s", DB.replace("SQLite", "DuckDB"))
        self.assertEqual(self.look("s")["db"]["status"], "open")
        with patch.object(asks.time, "time", return_value=self.clock + 5):
            asks.set_status("k", "db", "hidden")
        self.assertEqual(self.look("s")["db"]["status"], "hidden")

    def test_reopened_by_the_user_stays_open_after_the_agents_done(self):
        self.say("s", DB + '\n<ask id="db" done/>')
        self.assertEqual(self.look("s")["db"]["status"], "done")
        asks.set_status("k", "db", "open")
        self.say("s", "more")
        self.assertEqual(self.look("s")["db"]["status"], "open")

    def test_rewind_drops_questions_and_brings_older_ones_back(self):
        a = self.say("s", DB, uuid="a")
        p = self.say("s", "go on", uuid="p", parent=a, kind="user", promptSource="typed")
        self.say("s", '<ask id="db" done/>\n<ask id="new">New?</ask>', uuid="b", parent=p)
        self.assertEqual({k: r["status"] for k, r in self.look("s").items()}, {"db": "done", "new": "open"})
        self.say("s", "something else", uuid="q", parent=a, kind="user", promptSource="typed")
        self.say("s", "fine", uuid="c", parent="q")
        self.assertEqual({k: r["status"] for k, r in self.look("s").items()}, {"db": "open"})

    def test_a_question_corrected_in_edit_mode(self):
        self.say("s", DB)
        self.look("s")
        path = self.root / "s.jsonl"

        def correct(old, new):
            path.write_text(path.read_text().replace(old, new))
            transcript.forget(str(path))
            return self.look("s")["db"]
        rec = correct("Which", "What")
        self.assertEqual((rec["question"], rec["status"]), ("What database?", "open"))
        asks.set_status("k", "db", "done")
        rec = correct("What", "Which nice")
        self.assertEqual((rec["question"], rec["status"]), ("Which nice database?", "done"))

    def test_asked_again_after_a_rewind_took_the_settled_question_back(self):
        p = self.say("s", "hi", uuid="p", kind="user", promptSource="typed")
        q = self.say("s", "go", uuid="q", parent=p, kind="user", promptSource="typed")
        self.say("s", DB, uuid="a", parent=q)
        self.look("s")
        with patch.object(asks.time, "time", return_value=self.clock + 5):
            self.answer(None)
        self.say("s", "go differently", uuid="r", parent=p, kind="user", promptSource="typed")
        self.say("s", DB, uuid="b", parent="r")
        rec = self.look("s")["db"]
        self.assertEqual((rec["status"], rec.get("answer")), ("open", None))
        with patch.object(asks.time, "time", return_value=self.clock + 5):
            self.answer(None)
        self.say("s", DB, parent="b")                                     # only repeated: stays answered
        self.assertEqual(self.look("s")["db"]["status"], "answered")

    def test_survives_a_smaller_copy_but_not_a_rewind_copy(self):
        self.say("s", DB)
        self.look("s")
        self.say("s", '<ask id="path">Where?</ask>')
        self.look("s")
        asks.set_status("k", "path", "done")
        self.say("distilled", "summary only")
        rows = self.look("distilled")
        self.assertEqual([(r["id"], r["status"], r["sid"]) for r in rows.values()], [("db", "open", "s"), ("path", "done", "s")])
        self.say("distilled", '<ask id="late">Late?</ask>')
        self.look("distilled")
        self.say("rewound", "earlier part")
        self.assertEqual(set(self.look("rewound", rewound_from="distilled")), {"db", "path"})

    def test_done_for_a_question_that_was_distilled_away(self):
        self.say("s", DB)
        self.look("s")
        self.say("distilled", '<ask id="db" done/>')
        self.assertEqual(self.look("distilled")["db"]["status"], "done")

    def test_forks(self):
        self.say("s", DB)
        self.look("s")
        asks.set_status("k", "db", "done")
        # Both lines went on: what was settled before stays settled in the new row.
        self.assertEqual(self.look("s", key="split")["db"]["status"], "done")
        # A fork for another task has only its own questions.
        self.assertEqual(self.look("s", key="task", own_since=self.clock + 1), {})

    def answer(self, message="m" * 32):
        asks.answered({"key": "k", "answers": {"db": {"pick": "SQLite", "text": "small"}}, "notneeded": ["path"]}, message)
        return message

    def test_answer_comes_back_until_its_message_arrives(self):
        self.say("s", DB + '\n<ask id="path">Where?</ask>')
        self.look("s")
        asks.set_status("k", "path", "notneeded")
        self.assertTrue(self.look("s")["path"]["tell"])
        message = self.answer()
        self.assertEqual(self.look("s")["db"]["status"], "open")          # not in the outbox: asked for a confirmation
        outbox.add("s", "text", client_id=message)
        rows = self.look("s")
        self.assertEqual((rows["db"]["status"], rows["path"].get("tell")), ("answered", None))
        for state in ("failed", "cancelled"):
            outbox.finish("s", [message], "no") if state == "failed" else outbox.cancel("s", message)
            rows = self.look("s")
            self.assertEqual((rows["db"]["status"], rows["db"]["answer"], rows["path"]["tell"]),
                             ("open", {"pick": "SQLite", "text": "small"}, True))
        message = self.answer("n" * 32)
        outbox.add("s", "text", client_id=message, state="sending")
        outbox.finish("s", [message], state="handed")
        rows = self.look("s")
        self.assertNotIn("message", rows["db"])
        self.assertEqual((rows["db"]["status"], rows["path"].get("tell")), ("answered", None))
        outbox.OUTBOX = str(self.root / "gone.json")                      # an old receipt is no longer needed
        self.assertEqual(self.look("s")["db"]["status"], "answered")

    def test_a_send_that_never_reached_the_server_still_carries_its_answers(self):
        self.say("s", DB)
        self.look("s")
        body = {"sid": "s", "client_id": "a" * 32, "text": "Answer", "asks": {"key": "k", "answers": {"db": {"pick": "SQLite"}}}}
        server.api_send_status(body)
        self.assertEqual(self.look("s")["db"]["status"], "answered")
        outbox.finish("s", ["a" * 32], "Delivery could not be confirmed")
        self.assertEqual(self.look("s")["db"]["status"], "open")
        outbox.finish("s", ["a" * 32], state="queued")                    # Retry
        self.assertEqual(self.look("s")["db"]["status"], "answered")

    def test_old_conversations_are_not_read_and_restarts_continue(self):
        self.say("s", DB)
        (self.root / "asks.json").write_text(json.dumps({"since": os.stat(self.root / "s.jsonl").st_mtime + 5, "branches": {}}))
        self.assertEqual(self.look("s"), {})
        self.assertEqual(asks._files, {})
        (self.root / "asks.json").write_text('{"since": 0, "branches": {}}')
        self.look("s")
        asks.save_seen()
        saved = json.loads(json.dumps(asks._files))
        asks._files.clear()
        asks._merged.clear()
        asks.load_seen()
        self.assertEqual(asks._files, saved)
        self.say("s", '<ask id="b">B?</ask>')
        with patch.object(asks.fastjson, "loads", wraps=asks.fastjson.loads) as loads:
            self.assertEqual(list(self.look("s")), ["db", "b"])
        self.assertLess(loads.call_count, 20)
        self.assertIn(b"B?", loads.call_args_list[0].args[0])             # the first block wasn't parsed again

    def test_partial_and_replaced_files(self):
        self.say("s", DB)
        with open(self.root / "s.jsonl", "a") as f:
            f.write('{"type": "assistant", "half')
        self.assertEqual(list(self.look("s")), ["db"])
        with open(self.root / "s.jsonl", "w"):
            pass
        self.say("s", '<ask id="b">B?</ask>')
        self.assertEqual(set(self.look("s")), {"db", "b"})

    def test_page_row_carries_questions(self):
        self.assertNotIn("asks", events.session_row({"sid": "s"}, {}, None))
        self.assertEqual(events.session_row({"sid": "s"}, {}, [1])["asks"], [1])


class HookTest(unittest.TestCase):
    def test_session_start_gives_the_rule_without_a_server(self):
        hook = Path(server.HERE) / "hooks" / "sess_hook.py"
        env = {**os.environ, "SESS_DIR": "/nonexistent"}
        out = subprocess.run([sys.executable, str(hook)], input='{"hook_event_name": "SessionStart"}', env=env,
                             capture_output=True, text=True, timeout=20)
        rule = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(rule["hookEventName"], "SessionStart")
        self.assertIn("<ask id=", rule["additionalContext"])
        self.assertTrue(rule["additionalContext"].startswith(attention.RULE))
        self.assertLess(len(rule["additionalContext"]), 3000)
        self.assertIn("<report id=", rule["additionalContext"])
        self.assertEqual(found(rule["additionalContext"]), [])            # quoting the rule asks nothing
        broken = subprocess.run([sys.executable, str(hook)], input="{", env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual((broken.returncode, broken.stdout, broken.stderr), (0, "", ""))

    def test_the_installed_copy_runs_on_its_own(self):
        """Claude keeps this command while a session runs, also after Simmer moved or was deleted."""
        with tempfile.TemporaryDirectory() as temp, patch.object(actions, "SESS", os.path.join(temp, "a state")):
            actions.install_hooks()
            env = {"HOME": temp, "PATH": "/usr/bin:/bin"}
            start = subprocess.run(actions.hook_command("sess_hook.py"), shell=True, input='{"hook_event_name": "SessionStart"}',
                                   cwd="/", env=env, capture_output=True, text=True, timeout=20)
            self.assertIn("<ask id=", start.stdout, start.stderr)
            sid = "9" * 8 + "-9999-9999-9999-999999999999"
            line = subprocess.run(actions.hook_command("status_line.py", "b"), shell=True, input=json.dumps({"session_id": sid}),
                                  cwd="/", env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(line.stderr, "")
            self.assertEqual(json.loads(Path(actions.SESS, "status", f"b-{sid}.json").read_text())["account"], "b")
            self.assertNotIn(server.HERE, Path(actions.SESS, "hooks", "sess_hook.py").read_text())

    def test_all_accounts_get_the_hook(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(actions, "SESS", temp), \
                patch.object(actions, "HOOKS_SETTINGS", os.path.join(temp, "h.json")), \
                patch.object(actions.claude_profiles, "configured",
                             return_value=[SimpleNamespace(id=letter) for letter in "abc"]):
            actions.write_hooks_settings()
            for name in ("h.json", "hooks-settings-b.json", "hooks-settings-c.json"):
                self.assertIn("SessionStart", json.loads((Path(temp) / name).read_text())["hooks"])


if __name__ == "__main__":
    unittest.main()
