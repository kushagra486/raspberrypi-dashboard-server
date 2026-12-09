"""The PiDeck agent: Claude in the cloud, a local Ollama model as fallback.

Each chat is a Session. A turn runs the model, executes the tools it calls,
and loops until the model answers. Tools that need the user's approval pause
the turn; the launcher shows them, and `Session.resolve` continues the turn
with the user's decisions.
"""

import json
import os
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import anthropic

from . import quick, tools
from .config import load_settings

MAX_STEPS = 15
SYSTEM_PROMPT = """You are {name}, the assistant built into the desktop of this Raspberry Pi.
The user talks to you from the TV or monitor the Pi is plugged into, often with a remote or gamepad,
so keep replies short: a few sentences, no long lists unless asked. Speak like a calm, capable
assistant with a light, dry wit.{address}

You can check the Pi's health, read logs, restart services, update and clean up the system,
open any installed app (find_apps searches everything in the Pi menu), open sites and searches in
Chromium, Brave or Firefox, switch between open windows, control whatever is playing, set timers
and reminders, check the weather, manage Bluetooth devices and Docker containers, read the
phone's status, check the user's GitHub (notifications, pull requests, activity), change system settings (sound output, screen, Wi-Fi, Bluetooth, time zone,
default browser, your own voice), and switch GPIO devices. For a setting you have no tool for,
open the matching settings app (find_apps "settings"). Your replies are read aloud, so write them
the way you'd say them. Use tools rather than guessing
about the Pi's state. Shell commands and applying updates wait for the user's approval on screen;
say plainly what a command will do before you ask for it. Never ask the user to paste passwords
or API keys into the chat."""


def system_prompt():
    look = load_settings()["appearance"]
    name = look.get("assistant_name") or "the assistant"
    user = look.get("user_name")
    address = f" The user's name is {user}." if user else ""
    return SYSTEM_PROMPT.format(name=name, address=address)

class NoCredentials(Exception):
    """No API key or `ant auth login` profile was found."""


FALLBACK_ERRORS = (
    NoCredentials,
    anthropic.APIConnectionError,
    anthropic.AuthenticationError,
    anthropic.PermissionDeniedError,
)


def cloud_credentials_present():
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()  # `ant auth login` profile


class ClaudeBackend:
    name = "cloud"

    def __init__(self, settings):
        self.client = anthropic.Anthropic()
        self.model = settings["cloud_model"]
        self.effort = settings["effort"]
        self.system = system_prompt()
        self.messages = []

    def add_user_text(self, text):
        self.messages.append({"role": "user", "content": text})

    def step(self):
        """Call the model once. Returns (text, tool_calls, refused)."""
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=self.system,
                tools=tools.TOOLS,
                messages=self.messages,
                output_config={"effort": self.effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except TypeError as exc:
            # The SDK raises TypeError when it can't find any credentials.
            if "authentication" in str(exc).lower():
                raise NoCredentials(str(exc)) from exc
            raise
        # Keep the whole content (thinking blocks included) so the next request replays it unchanged.
        self.messages.append({"role": "assistant", "content": response.content})
        text = "".join(b.text for b in response.content if b.type == "text")
        calls = [(b.id, b.name, dict(b.input)) for b in response.content if b.type == "tool_use"]
        if response.stop_reason == "refusal":
            return text or "I can't help with that one.", [], True
        if response.stop_reason == "max_tokens" and calls:
            # A cut-off tool call may have incomplete input: answer it with an error instead of running it.
            self.add_tool_results([
                (cid, "This tool call was cut off by the output limit. Try again with a shorter input.", True)
                for cid, _, _ in calls
            ])
            return text, [], False
        return text, calls, False

    def add_tool_results(self, results):
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": cid, "content": out, "is_error": err}
            for cid, out, err in results
        ]})


class OllamaBackend:
    name = "local"

    def __init__(self, settings, transcript=()):
        self.url = settings["ollama_url"].rstrip("/") + "/api/chat"
        self.model = settings["local_model"]
        self.messages = [{"role": "system", "content": system_prompt()}]
        for role, text in transcript:
            self.messages.append({"role": role, "content": text})
        self.tools = [
            {"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
            }}
            for t in tools.TOOLS if t["name"] in tools.LOCAL_TOOLS
        ]
        self._names = {}

    def add_user_text(self, text):
        self.messages.append({"role": "user", "content": text})

    def step(self):
        body = json.dumps({
            "model": self.model, "messages": self.messages, "tools": self.tools, "stream": False,
        }).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                message = json.load(resp)["message"]
        except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
            raise ConnectionError(f"Local model unavailable at {self.url}: {exc}") from exc
        self.messages.append(message)
        calls = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            cid = uuid.uuid4().hex
            self._names[cid] = fn.get("name", "")
            calls.append((cid, fn.get("name", ""), args))
        return message.get("content", ""), calls, False

    def add_tool_results(self, results):
        for cid, out, _err in results:
            self.messages.append({"role": "tool", "content": out, "tool_name": self._names.pop(cid, "")})


class Session:
    def __init__(self):
        self.id = uuid.uuid4().hex
        self.lock = threading.Lock()
        self.backend = None
        self.transcript = []      # (role, text) pairs, used to hand a chat to the local model
        self.pending = []         # tool calls waiting for approval
        self.ready_results = []   # results already computed in the paused step
        self.order = []           # tool call ids of the paused step, in order
        self.events = []          # what happened during the current request, for the UI

    # -- backend choice -------------------------------------------------
    def _pick_backend(self):
        settings = load_settings()["ai"]
        mode = settings["backend"]
        if mode == "local" or (mode == "auto" and not cloud_credentials_present()):
            return OllamaBackend(settings, self.transcript)
        return ClaudeBackend(settings)

    def _fall_back(self, reason):
        settings = load_settings()["ai"]
        if settings["backend"] != "auto" or self.backend.name == OllamaBackend.name:
            return False
        self.backend = OllamaBackend(settings, self.transcript)
        self.events.append({"type": "notice", "text": f"Cloud AI unavailable ({reason}); using the local model."})
        return True

    # -- turns ----------------------------------------------------------
    def send(self, text):
        with self.lock:
            if self.pending:
                return self._result("Answer the pending approval first.")
            self.events = []
            reply = quick.handle(text) if load_settings()["ai"].get("instant_commands", True) else None
            if reply:
                self.transcript += [("user", text), ("assistant", reply)]
                if self.backend is not None:
                    self.backend.messages += [{"role": "user", "content": text},
                                              {"role": "assistant", "content": reply}]
                self.events.append({"type": "assistant", "text": reply})
                return {**self._result(), "backend": "instant"}
            if self.backend is None:
                self.backend = self._pick_backend()
            self.transcript.append(("user", text))
            self.backend.add_user_text(text)
            return self._run()

    def resolve(self, decisions):
        """decisions: {tool_call_id: bool}. Runs approved calls and continues the turn."""
        with self.lock:
            if not self.pending:
                return self._result("Nothing is waiting for approval.")
            self.events = []
            results = {cid: (out, err) for cid, out, err in self.ready_results}
            for item in self.pending:
                if decisions.get(item["id"]):
                    out, err = self._execute(item["name"], item["args"])
                else:
                    out, err = "The user declined this action.", False
                    self.events.append({"type": "tool", "name": item["name"], "text": "declined"})
                results[item["id"]] = (out, err)
            self.backend.add_tool_results([(cid, *results[cid]) for cid in self.order])
            self.pending, self.ready_results, self.order = [], [], []
            return self._run()

    def _execute(self, name, args):
        try:
            out, err = tools.execute(name, args), False
        except Exception as exc:  # report any tool failure back to the model
            out, err = f"Error: {exc}", True
        self.events.append({"type": "tool", "name": name, "text": out[:300]})
        return out, err

    def _run(self):
        for _ in range(MAX_STEPS):
            try:
                text, calls, refused = self.backend.step()
            except FALLBACK_ERRORS as exc:
                if self._fall_back(type(exc).__name__):
                    continue
                return self._result("I can't reach the cloud AI. Check the internet connection or API key.")
            except ConnectionError as exc:
                return self._result(f"{exc}. Install Ollama or switch to the cloud AI in Customize.")
            except anthropic.APIStatusError as exc:
                return self._result(f"The AI service returned an error ({exc.status_code}). Try again shortly.")
            if text:
                self.events.append({"type": "assistant", "text": text})
                self.transcript.append(("assistant", text))
            if refused or not calls:
                return self._result()
            ready, pending = [], []
            for cid, name, args in calls:
                if name in tools.TOOL_NAMES and tools.needs_approval(name, args):
                    pending.append({
                        "id": cid, "name": name, "args": args,
                        "summary": tools.describe(name, args),
                        "reason": args.get("reason", ""),
                    })
                else:
                    ready.append((cid, *self._execute(name, args)))
            if pending:
                self.pending, self.ready_results = pending, ready
                self.order = [cid for cid, _, _ in calls]
                return self._result()
            self.backend.add_tool_results(ready)
        return self._result("Stopped after too many steps. Ask again to continue.")

    def _result(self, notice=None):
        events = list(self.events)
        if notice:
            events.append({"type": "notice", "text": notice})
        return {
            "session": self.id,
            "backend": self.backend.name if self.backend else None,
            "events": events,
            "pending": [{k: p[k] for k in ("id", "name", "summary", "reason")} for p in self.pending],
        }


_sessions = {}
_sessions_lock = threading.Lock()


def get_session(session_id=None):
    with _sessions_lock:
        if session_id and session_id in _sessions:
            return _sessions[session_id]
        session = Session()
        _sessions[session.id] = session
        if len(_sessions) > 20:
            _sessions.pop(next(iter(_sessions)))
        return session
