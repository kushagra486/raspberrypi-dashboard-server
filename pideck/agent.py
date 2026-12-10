"""The PiDeck agent: free cloud models first, then Claude, then a local model.

The order is settings ai.chain (see providers.py for the free providers).
When one can't answer (no key, rate limit, outage) the turn moves to the next.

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

from . import memory, providers, quick, router, tools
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
    return SYSTEM_PROMPT.format(name=name, address=address) + memory.prompt_section()

DEFAULT_CHAIN = ["gemini", "groq", "nvidia", "openrouter", "mistral", "cloudflare", "claude", "local"]
LABELS = {"claude": "Claude", "local": "the local model"}


def label(name):
    return LABELS.get(name) or providers.PROVIDERS.get(name, {}).get("name", name)


class NoCredentials(Exception):
    """No API key or `ant auth login` profile was found."""


FALLBACK_ERRORS = (
    NoCredentials,
    anthropic.APIConnectionError,
    anthropic.AuthenticationError,
    anthropic.PermissionDeniedError,
)


def cloud_ready():
    """Is any cloud AI (a free provider or Claude) set up?"""
    return cloud_credentials_present() or any(providers.has_key(p) for p in providers.PROVIDERS)


def model_list():
    """Every model JARVIS can route to, for the AI Router page and the phone. Names only, never keys."""
    ai = load_settings()["ai"]
    out = []
    for pid, p in providers.PROVIDERS.items():
        out.append({
            "id": pid, "name": p["name"], "model": (ai.get("provider_models") or {}).get(pid)
            or p.get("model") or providers._models.get(pid) or "picked automatically",
            "ready": providers.has_key(pid), "resting": providers.cooling_down(pid),
            "best_for": [router.TASKS[t] for t, order in router.PREFER.items() if order[0] == pid],
        })
    out.append({"id": "claude", "name": "Claude", "model": ai.get("cloud_model"),
                "ready": cloud_ready(), "resting": False, "best_for": []})
    out.append({"id": "local", "name": "Local (Ollama)", "model": ai.get("local_model"),
                "ready": True, "resting": False, "best_for": ["Offline fallback"]})
    return out


def cloud_credentials_present():
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()  # `ant auth login` profile


class ClaudeBackend:
    name = "claude"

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
        self.transcript = []      # (role, text) pairs, used to hand a chat to another backend
        self.pending = []         # tool calls waiting for approval
        self.ready_results = []   # results already computed in the paused step
        self.order = []           # tool call ids of the paused step, in order
        self.events = []          # what happened during the current request, for the UI
        self.tried = set()        # backends that failed during the current turn
        self.task, self.why = "general", ""
        self.route_id = None

    # -- backend choice -------------------------------------------------
    def _candidates(self):
        """Backends to try, best first, skipping ones without keys or resting after a rate limit."""
        settings = load_settings()["ai"]
        mode = settings["backend"]
        if mode == "local":
            return ["local"]
        if mode == "cloud":
            return ["claude", "local"]
        chain = list(settings.get("chain") or DEFAULT_CHAIN)
        # Providers added after the chain was saved join just before Claude and local.
        missing = [p for p in providers.PROVIDERS if p not in chain]
        tail = next((i for i, c in enumerate(chain) if c not in providers.PROVIDERS), len(chain))
        chain[tail:tail] = missing
        if settings.get("routing", "task") == "task":
            chain = router.order(chain, self.task)
        out = []
        for name in chain:
            if name in providers.PROVIDERS:
                if providers.has_key(name) and not providers.cooling_down(name):
                    out.append(name)
            elif name == "claude":
                if cloud_credentials_present():
                    out.append(name)
            elif name == "local":
                out.append(name)
        return out or ["local"]

    def _make(self, name):
        settings = load_settings()["ai"]
        if name == "local":
            return OllamaBackend(settings, self.transcript)
        if name == "claude":
            return ClaudeBackend(settings)
        return providers.CompatBackend(name, system_prompt(), self.transcript)

    def _switch(self, failed=None, reason=""):
        """Move to the best backend not yet tried this turn. Returns False when none is left."""
        if failed:
            self.tried.add(failed)
        for name in self._candidates():
            if name in self.tried:
                continue
            try:
                backend = self._make(name)
            except providers.ProviderError as exc:
                self.tried.add(name)
                reason = exc.reason
                continue
            if failed:
                self.events.append({"type": "notice",
                                    "text": f"{label(failed)}: {reason}. Switching to {label(name)}."})
                if self.route_id:
                    router.switched(self.route_id, failed, reason, name, getattr(backend, "model", ""))
            self.backend = backend
            return True
        return False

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
            self.tried = set()
            self.transcript.append(("user", text))
            self.task, self.why = router.classify(text)
            ranked = self._candidates()
            current = self.backend.name if self.backend else None
            if current not in ranked or ranked.index(current) > 0:
                # Unavailable now, a better one is back (a rate limit has passed),
                # or another model suits this question better: start from the top.
                if not self._switch():
                    return self._result("No AI is available. Add a free key in Customize > AI, or install Ollama.")
            else:
                self.backend.add_user_text(text)
            self.route_id = router.start(text, self.task, self.why, self.backend.name,
                                         getattr(self.backend, "model", ""))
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
            if self.route_id:
                router.waiting(self.route_id, False)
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
            except providers.ProviderError as exc:
                if self._switch(self.backend.name, exc.reason):
                    continue
                return self._result(f"{exc}. No other AI is available right now.")
            except FALLBACK_ERRORS as exc:
                if self._switch(self.backend.name, type(exc).__name__):
                    continue
                return self._result("I can't reach any AI. Check the internet connection or API keys.")
            except ConnectionError as exc:
                if self._switch(self.backend.name, "unavailable"):
                    continue
                return self._result(f"{exc}. Add a free key in Customize > AI, or install Ollama.")
            except anthropic.APIStatusError as exc:
                if self._switch(self.backend.name, f"error {exc.status_code}"):
                    continue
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
        if self.route_id:
            if self.pending:
                router.waiting(self.route_id)
            else:
                router.finish(self.route_id, "failed" if notice and not any(
                    e["type"] == "assistant" for e in self.events) else "answered")
        events = list(self.events)
        if notice:
            events.append({"type": "notice", "text": notice})
        return {
            "session": self.id,
            "backend": self.backend.name if self.backend else None,
            "model": getattr(self.backend, "model", None) if self.backend else None,
            "task": self.task,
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
