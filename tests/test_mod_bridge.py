"""The bridge to sess's mod, with a stand-in for the mod."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import http.client
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import actions
import driver
import mod_bridge
import server
import transcript
import usage_ledger


class Mod(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("sess", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(self.path)

    def ask(self, path, body):
        self.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        return json.loads(self.getresponse().read())

    def serve(self, sid, answer, count=1):
        def work():
            while self.left > 0:
                if "n" in (c := self.ask("/next", {"sid": sid})):
                    self.left -= 1
                    self.got.append(c)
                    if (value := answer(c)) is not None:
                        self.ask("/done", {"n": c["n"], "value": value})
        self.left, self.got = count, []
        def quiet():
            try:
                work()
            except (OSError, http.client.HTTPException):
                pass        # the test ended first
        thread = threading.Thread(target=quiet, daemon=True)
        thread.start()
        return thread


class BridgeTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        self.enterContext(patch.object(mod_bridge, "SOCKET", os.path.join(folder, "mod.sock")))
        self.enterContext(patch.object(mod_bridge, "MOD", os.path.join(folder, "mod")))
        mod_bridge._sessions.clear()
        running = mod_bridge.start()
        self.addCleanup(running.server_close)
        self.addCleanup(running.shutdown)

    def mod(self):
        mod = Mod(mod_bridge.SOCKET)
        self.addCleanup(mod.close)
        return mod

    def wait(self, sid, generation=1):
        with mod_bridge._changed:
            self.assertTrue(mod_bridge._changed.wait_for(
                lambda: (s := mod_bridge._sessions.get(sid)) and s.waiting and s.generation >= generation, 5))

    def test_a_command_goes_out_and_its_answer_comes_back(self):
        mod = self.mod()
        mod.serve("a", lambda c: {"sent": c["text"]})
        self.wait("a")
        self.assertEqual(mod_bridge.call("a", "send", text="zażółć\n" * 2000), {"sent": "zażółć\n" * 2000})

    def test_without_the_mod_nothing_is_sent(self):
        with self.assertRaises(mod_bridge.NotSent):
            mod_bridge.call("nobody", "send", text="x")

    def test_no_answer_after_the_handover_is_not_the_same_as_not_sent(self):
        self.mod().serve("a", lambda _c: None)
        self.wait("a")
        with self.assertRaises(mod_bridge.Unanswered):
            mod_bridge.call("a", "send", timeout=0.1, text="x")

    def test_a_closed_session_never_takes_a_command(self):
        dead = self.mod()
        dead.request("POST", "/next", json.dumps({"sid": "a"}))
        self.wait("a")
        dead.close()
        with self.assertRaises(mod_bridge.NotSent):
            mod_bridge.call("a", "send", text="x")
        mod = self.mod()
        mod.serve("a", lambda _c: {"sent": True})
        self.wait("a", 2)
        self.assertEqual(mod_bridge.call("a", "send", text="y"), {"sent": True})
        self.assertEqual([c["text"] for c in mod.got], ["y"])       # the abandoned one is gone for good

    def test_the_newest_connection_replaces_the_old_one(self):
        old, answer = self.mod(), []
        thread = threading.Thread(target=lambda: answer.append(old.ask("/next", {"sid": "a"})))
        thread.start()
        self.wait("a")
        self.mod().serve("a", lambda _c: {"sent": True})
        thread.join(5)
        self.assertEqual(answer, [{"replaced": True}])

    def test_install_fills_in_the_socket_and_only_rewrites_changes(self):
        module = os.path.join(mod_bridge.MOD, "hooks", "register.ts")
        with open(module) as f:
            self.assertIn(f'const SOCKET = {json.dumps(mod_bridge.SOCKET)}\n', f.read())
        before = os.stat(module).st_mtime_ns
        mod_bridge.install()
        self.assertEqual(os.stat(module).st_mtime_ns, before)
        self.assertEqual(os.stat(mod_bridge.SOCKET).st_mode & 0o777, 0o600)
        self.assertEqual(mod_bridge.flags(), ["--plugin-dir", mod_bridge.MOD])


class InstallTests(unittest.TestCase):
    def test_finder_files_do_not_stop_the_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "mod")
            os.makedirs(os.path.join(source, ".claude-plugin"))
            with open(os.path.join(source, ".DS_Store"), "wb") as f:
                f.write(b"\x00\xd1\x00")
            with open(os.path.join(source, ".claude-plugin", "plugin.json"), "w") as f:
                f.write("{}")
            target = os.path.join(tmp, "installed")
            with patch.object(mod_bridge, "HERE", tmp), patch.object(mod_bridge, "MOD", target):
                mod_bridge.install()
            self.assertEqual(os.listdir(target), [".claude-plugin"])
            self.assertEqual(os.listdir(os.path.join(target, ".claude-plugin")), ["plugin.json"])


class BoxTests(unittest.TestCase):
    """Your message goes into Claude's input box through the mod, then Enter. It must never be sent twice."""

    def setUp(self):
        self.box, self.entered, self.aside, self.viewers = "", [], [], False
        self.after_enter = lambda: ""           # what the box holds once Enter was pressed
        self.enterContext(patch.object(mod_bridge, "connected", return_value=True))
        self.enterContext(patch.object(mod_bridge, "call", side_effect=self.call))
        self.enterContext(patch.object(driver, "press_enter", side_effect=self.press))
        self.enterContext(patch.object(server, "transcript_of", return_value="t.jsonl"))
        self.delivered = self.enterContext(patch.object(driver, "delivered", return_value=""))

    def call(self, _sid, op, *, timeout=None, text=None):
        if op == "fill":
            self.box = text[:12000]
            return {"filled": True, "text": self.box}
        if self.entered:
            self.box = self.after_enter()
        return {"text": self.box}

    def press(self, _sid, _job, _busy, ready):
        position = ready(lambda: self.viewers)
        self.entered.append(self.box)
        return position, 5.0

    def send(self, text, images=(), known=()):
        return server.send_through_box("s", "j", text, list(images), lambda: None, False, known=known, replace=False,
                                       set_aside=self.aside.append)

    def test_the_whole_message_is_entered_once(self):
        text = "Zażółć 👩‍💻\n\tindented\n\n/usr/bin and @me"
        self.assertEqual(self.send(text)[2], text + " ")
        self.assertEqual(self.entered, [text + " "])

    def test_what_only_works_typed_is_typed(self):
        for text in ("/compact", "!ls", "# note", "  "):
            self.assertIsNone(self.send(text))
        self.assertIsNone(self.send("look", ["/tmp/a.png"]))
        self.assertEqual(self.entered, [])

    def test_a_message_the_box_cuts_short_is_typed_and_the_box_emptied(self):
        self.assertIsNone(self.send("x" * 20000))
        self.assertEqual((self.entered, self.box), ([], ""))

    def test_a_long_message_claude_shows_shortened_is_still_the_whole_message(self):
        lines = [f"line {i} of a long message" for i in range(900)]
        text = "\n".join(lines)
        shown = "\n".join([*lines[:20], "[...Truncated text #2 +860 lines...]", *lines[-20:]])
        self.assertTrue(driver.box_holds(shown, text))
        self.assertFalse(driver.box_holds(shown, text.replace("line 899", "line 898")))
        self.assertFalse(driver.box_holds(text[:-1], text))

    def test_losing_the_mod_after_enter_never_sends_it_again(self):
        def gone():
            raise mod_bridge.NotSent
        self.after_enter = gone
        self.assertTrue(self.send("hello")[0]["submitted"])
        self.assertEqual(self.entered, ["hello"])

    def test_still_in_the_box_is_typed_unless_the_transcript_has_it(self):
        self.after_enter = lambda: "hello"
        self.assertIsNone(self.send("hello"))
        self.entered.clear()
        self.delivered.return_value = "delivered"
        self.assertTrue(self.send("hello")[0]["submitted"])

    def test_someone_elses_draft_is_kept(self):
        self.box = "half a thought"
        self.viewers = True
        with self.assertRaisesRegex(driver.DriverError, "half a thought"):
            self.send("hello")
        self.assertEqual((self.box, self.entered), ("half a thought", []))
        self.viewers = False
        self.assertTrue(self.send("hello")[0]["submitted"])
        self.assertEqual(self.aside, ["half a thought"])

    def test_a_leftover_of_our_own_is_replaced_silently(self):
        self.box, self.viewers = "an earlier mess", True
        self.assertTrue(self.send("hello", known=["an earlier message"])[0]["submitted"])
        self.assertEqual(self.aside, [])

    def test_an_open_question_stops_it_before_enter(self):
        with patch.object(driver, "press_enter", side_effect=driver.DriverError("a dialog is open in the session")):
            self.assertRaisesRegex(driver.DriverError, "dialog", self.send, "hello")


class TurnStateTests(unittest.TestCase):
    def setUp(self):
        mod_bridge._sessions.clear()
        self.session = mod_bridge._sessions.setdefault("s", mod_bridge._Session())
        self.session.waiting = True

    def note(self, running, changes, load=1):
        return mod_bridge._note_turn(self.session, {"running": running, "changes": changes, "load": load})

    def test_a_taken_back_message_is_not_a_running_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "s.jsonl")
            with open(path, "w") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "taken back"}}) + "\n")
            self.assertFalse(server.main_turn_ended(path))      # all the transcript can say
            self.note(False, 1)
            self.assertTrue(server.main_turn_ended(path))
            self.note(True, 2)
            self.assertFalse(server.main_turn_ended(path))

    def test_late_reports_and_unknown_states(self):
        self.assertTrue(self.note(True, 2))
        self.assertFalse(self.note(False, 1))                   # sent earlier, arrived later
        self.assertTrue(mod_bridge.turn_running("s"))
        self.note(None, 0, load=2)                              # reloaded in the middle of a turn
        self.assertIsNone(mod_bridge.turn_running("s"))
        self.session.waiting = False                            # closed
        self.note(True, 1, load=2)
        self.assertIsNone(mod_bridge.turn_running("s"))


class StopTests(unittest.TestCase):
    def test_stop_presses_esc_when_the_mod_has_no_turn(self):
        for outcome in ({"stopped": False}, None):
            with patch.object(mod_bridge, "call", side_effect=None if outcome else mod_bridge.NotSent,
                              return_value=outcome):
                self.assertIsNone(server.stop_through_mod("s", "j", None, []))

    def test_a_message_that_is_still_being_recorded_comes_back(self):
        found = iter((None, None, ("my text", "u1")))
        with patch.object(mod_bridge, "call", side_effect=[{"stopped": True}, {"rewound": True}]), \
                patch.object(server, "unanswered_prompt", side_effect=lambda *_: next(found)), \
                patch.object(server, "prompt_recorded", return_value=False):
            self.assertEqual(server.stop_through_mod("s", "j", None, ["my text"], "my text")["restored"], "my text")

    def test_an_answered_message_is_not_waited_for(self):
        with patch.object(mod_bridge, "call", return_value={"stopped": True}), \
                patch.object(server, "unanswered_prompt", return_value=None) as look, \
                patch.object(server, "prompt_recorded", return_value=True):
            self.assertNotIn("restored", server.stop_through_mod("s", "j", None, ["my text"], "my text"))
            look.assert_called_once()

    def test_only_an_unanswered_message_comes_back(self):
        prompt = {"type": "user", "promptSource": "system", "message": {"content": "my text"},
                  "origin": {"kind": "plugin", "name": "sess", "asUser": True}, "uuid": "u1"}
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
            f.write(json.dumps(prompt) + "\n")
            f.flush()
            self.assertEqual(server.unanswered_prompt(f.name, ["other", "my text"]), ("my text", "u1"))
            self.assertIsNone(server.unanswered_prompt(f.name, ["other"]))
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hm"}]}}) + "\n")
            f.flush()
            self.assertEqual(server.unanswered_prompt(f.name, ["my text"]), ("my text", "u1"))
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Hi"}]}}) + "\n")
            f.flush()
            self.assertIsNone(server.unanswered_prompt(f.name, ["my text"]))


class TaskTests(unittest.TestCase):
    def call(self, answer=None, error=None):
        return patch.object(mod_bridge, "call", return_value=answer, side_effect=error)

    def test_stop_uses_the_screen_only_when_the_mod_never_got_it(self):
        body = {"sid": "s", "id": "a1", "type": "general-purpose", "started": 1.0}
        with self.call({"stopped": True}) as call, patch.object(driver, "stop_subagent") as typed:
            self.assertEqual(server.api_stop_agent(body), {"ok": True})
            self.assertEqual(call.call_args.kwargs, {"id": "a1"})
            typed.assert_not_called()
        with self.call(error=mod_bridge.NotSent), patch.object(server, "terminal_job", return_value="j"), \
                patch.object(driver, "stop_subagent", return_value={"ok": True}) as typed:
            server.api_stop_agent(body)
            typed.assert_called_once()
        for outcome in (dict(error=mod_bridge.Unanswered), dict(answer={"refused": "no such task"})):
            with self.call(**outcome), patch.object(driver, "stop_subagent") as typed:
                self.assertRaises(ValueError, server.api_stop_agent, body)
                typed.assert_not_called()
        with self.call(error=mod_bridge.NotSent):       # one command can't be stopped from the screen
            self.assertRaisesRegex(ValueError, "single command", server.api_stop_agent, {"sid": "s", "id": "b1"})

    def test_a_message_to_a_subagent_reports_what_happened(self):
        body = {"sid": "s", "id": "a1", "text": " hello "}
        with self.call({"sent": True}) as call:
            self.assertEqual(server.api_tell_agent(body), {"ok": True})
            self.assertEqual(call.call_args.kwargs, {"id": "a1", "text": "hello"})
        for outcome in (dict(error=mod_bridge.NotSent), dict(error=mod_bridge.Unanswered), dict(answer={"refused": "gone"})):
            with self.call(**outcome):
                self.assertRaises(ValueError, server.api_tell_agent, body)
        self.assertRaises(ValueError, server.api_tell_agent, {**body, "id": "../x"})
        self.assertRaises(ValueError, server.api_tell_agent, {**body, "text": "  "})

    def test_it_is_shown_as_the_users_in_the_subagent(self):
        origin = {"kind": "coordinator", "plugin": "sess"}
        told = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "KIWI", "origin": origin,
                                                     "isMeta": True}}
        woken = {"type": "user", "isMeta": True, "origin": origin, "message": {"content": "KIWI"}}
        for record in (told, woken):
            self.assertEqual([(r["k"], r["text"]) for r in transcript.rows_from_record(record, 0)], [("prompt", "KIWI")])
        told["attachment"]["origin"] = {"kind": "coordinator"}
        self.assertEqual(transcript.rows_from_record(told, 0), [])


class StopNoteTests(unittest.TestCase):
    """Recorded by Claude Code 2.1.351 after the mod stopped a background command."""
    note = {"type": "attachment", "attachment": {"type": "plugin_note", "plugin": "sess", "content": [], "heldContent": [
        "<task-notification>\n<task-id>bjt80alx9</task-id>\n<status>killed</status>\n<summary>The user stopped the "
        'background command "sleep 200" in Simmer</summary>\n</task-notification>']}}

    def test_a_stopped_command_counts_as_ended(self):
        self.assertEqual(transcript._task_notification(self.note), ("bjt80alx9", None))
        self.assertEqual(transcript.rows_from_record(self.note, 0), [])

    def test_another_plugins_note_does_not(self):
        other = {**self.note, "attachment": {**self.note["attachment"], "plugin": "other"}}
        self.assertIsNone(transcript._task_notification(other))


class EndingTests(unittest.TestCase):
    """Waking a session whose old process is still ending makes Claude start a copy."""

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(actions, "CLAUDE_HOME", home))
        self.enterContext(patch.dict(os.environ, {"SESS_CLAUDE_HOME": home}))
        self.enterContext(patch.dict(actions._ending, clear=True))
        os.makedirs(os.path.join(home, "sessions"))
        self.process = subprocess.Popen(["sleep", "30"])
        self.addCleanup(self.process.wait)
        self.addCleanup(self.process.kill)
        with open(os.path.join(home, "sessions", "1.json"), "w") as f:
            json.dump({"jobId": "j1", "pid": self.process.pid}, f)
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(actions.subprocess, "run", return_value=done):
            started = time.monotonic()
            actions.stop("j1")
            self.assertLess(time.monotonic() - started, 1)      # closing doesn't wait

    def test_waking_waits_for_the_old_process(self):
        def end():
            self.process.kill()
            self.process.wait()
        threading.Timer(0.4, end).start()
        started = time.monotonic()
        actions._wait_for_end("j1")
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertEqual(actions._ending, {})

    def test_it_never_waits_for_long_or_for_others(self):
        started = time.monotonic()
        actions._wait_for_end("another job")
        actions._wait_for_end("j1", seconds=0.2)
        self.assertLess(time.monotonic() - started, 1)


class SavedOptionsTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(actions, "CLAUDE_HOME", home))
        self.enterContext(patch.object(mod_bridge, "flags", return_value=["--plugin-dir", mod_bridge.MOD]))
        os.makedirs(os.path.join(home, "jobs", "j1"))
        self.path = os.path.join(home, "jobs", "j1", "state.json")

    def options(self, saved, sid="s1"):
        with open(self.path, "w") as f:
            json.dump(saved, f)
        actions._add_mod({"id": "j1", "sessionId": sid})
        with open(self.path) as f:
            return json.load(f)

    def test_the_mod_is_added_once_and_nothing_else_changes(self):
        saved = {"sessionId": "s1", "respawnFlags": ["--model", "opus"], "intent": "x", "bridgeSessionId": "b"}
        wanted = {**saved, "respawnFlags": ["--model", "opus", "--plugin-dir", mod_bridge.MOD]}
        self.assertEqual(self.options(saved), wanted)
        self.assertEqual(self.options(wanted), wanted)

    def refreshed(self, *commands, status=None):
        settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": c, "timeout": 5}]} for c in commands]},
                    "statusLine": {"type": "command", "command": status or "x"}, "env": {"A": "1"}}
        flags = self.options({"sessionId": "s1", "respawnFlags": ["--settings", json.dumps(settings), "--model", "opus"]}
                             )["respawnFlags"]
        self.assertEqual(flags[2:4], ["--model", "opus"])
        new = json.loads(flags[1])
        self.assertEqual(new["env"], {"A": "1"})
        self.assertEqual(actions.refresh_hooks(flags), flags)       # nothing left to change
        return [g["hooks"][0]["command"] for g in new["hooks"]["Stop"]] + [new["statusLine"]["command"]]

    def test_hooks_simmer_wrote_into_the_options_use_the_installed_copy(self):
        here, state = f"SESS_DIR={actions.SESS}", actions.SESS
        hook, line = actions.hook_command("sess_hook.py"), actions.hook_command("status_line.py")
        self.assertEqual(self.refreshed(f"{here} python3 /old/hooks/sess_hook.py", f"{here} /v/bin/python3 -B /old/hooks/sess_hook.py",
                                        status=f"python3 /old/hooks/claude_status.py {state}"), [hook, hook, line + " b"])
        self.assertEqual(self.refreshed(status=f"{here} /v/bin/python3 -B /old/hooks/status_line.py"), [line])
        self.assertEqual(self.refreshed(status=f"{here} /v/bin/python3 -B /old/hooks/status_line.py b"), [line + " b"])
        self.assertEqual(actions.refresh_hooks(["--settings", "/s/hooks-settings.json"]), ["--settings", "/s/hooks-settings.json"])

    def test_the_users_own_commands_stay(self):
        own = ["/x/agent-chat hook Stop", "python3 /project/tools/status_line.py --theme dark",
               "python3 /project/hooks/status_line.py", "SESS_DIR=/other python3 /project/hooks/sess_hook.py",
               f"SESS_DIR={actions.SESS} python3 /project/hooks/sess_hook.py --mine", "python3 /p/hooks/claude_status.py /other",
               f"SESS_DIR={actions.SESS} python3 /project/tools/status_line.py", "echo 'unbalanced"]
        self.assertEqual(self.refreshed(*own, status=own[1]), own + [own[1]])

    def test_anything_unexpected_is_left_alone(self):
        for saved, sid in (({"sessionId": "s1", "respawnFlags": []}, "s2"), ({"sessionId": "s1"}, "s1"),
                           ({"sessionId": "s1", "respawnFlags": "--model"}, "s1")):
            self.assertEqual(self.options(saved, sid), saved)


class OriginTests(unittest.TestCase):
    """Recorded by Claude Code 2.1.351 for messages sess sent through its mod."""
    ours = {"kind": "plugin", "name": "sess", "asUser": True}

    def prompt(self, origin):
        return {"type": "user", "message": {"role": "user", "content": "hello"}, "origin": origin,
                "promptSource": "system", "turnOrigin": "system"}

    def test_a_message_sent_from_sess_is_the_users(self):
        record = self.prompt(self.ours)
        self.assertEqual(transcript.human_input(record), ("hello", []))
        self.assertEqual(transcript.spoken_text(record), ("user", "hello"))
        self.assertEqual(transcript.rows_from_record(record, 0)[0]["source"], "typed")
        self.assertEqual(usage_ledger._prompt_source(record), "typed")

    def test_another_plugins_message_is_not(self):
        for origin in ({**self.ours, "name": "other"}, {"kind": "plugin", "name": "sess"}):
            record = self.prompt(origin)
            self.assertIsNone(transcript.human_input(record))
            self.assertIsNone(usage_ledger._prompt_source(record))

    def test_a_mid_turn_message_is_shown_as_the_users(self):
        record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "also this",
                                                       "origin": self.ours, "sentAs": "system"}}
        self.assertEqual([r["k"] for r in transcript.rows_from_record(record, 0)], ["prompt"])


if __name__ == "__main__":
    unittest.main()


class SettingsFileTests(unittest.TestCase):
    def test_sess_settings_file_loads_the_mod_so_it_survives_claude_restarting_a_session(self):
        import actions
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(actions, "SESS", temp), patch.object(actions, "HOOKS_SETTINGS", os.path.join(temp, "h.json")), \
                patch.object(mod_bridge, "MOD", os.path.join(temp, "mod")):
            actions.write_hooks_settings()
            with open(actions.HOOKS_SETTINGS) as f:
                settings = json.load(f)
        self.assertEqual(settings["env"], {"CLAUDE_CODE_PLUGIN_DIRS": os.path.join(temp, "mod")})
        self.assertIn("PermissionRequest", settings["hooks"])
