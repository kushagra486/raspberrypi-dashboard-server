"""Free cloud AI providers, reached through their OpenAI-compatible APIs.

JARVIS tries them in the order of settings ai.chain and moves on when one is
rate-limited, down or missing a key. Keys live in ~/.config/pideck/env
(mode 0600) as GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY,
MISTRAL_API_KEY, NVIDIA_API_KEY and CLOUDFLARE_API_TOKEN (with
CLOUDFLARE_ACCOUNT_ID); the launcher's Customize > AI section writes them
there. router.py decides which provider gets each question.

Model names on free tiers change every few months, so unless settings pick
one (ai.provider_models), each provider's model list is read once and the
best match for that provider's preference list is used.
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

from . import cloudflare, tools, usage
from .config import CONFIG_DIR, load_settings

ENV_FILE = CONFIG_DIR / "env"
KEY_RE = re.compile(r"^[A-Za-z0-9_\-.:]{10,300}$")

PROVIDERS = {
    "gemini": {
        "name": "Google Gemini",
        "base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key": "GEMINI_API_KEY",
        "signup": "https://aistudio.google.com/apikey",
        # The newest plain Flash model (not lite, preview or experimental).
        "prefer": [r"^gemini-[\d.]+-flash$", r"^gemini-[\d.]+-flash-lite$"],
        "tools": "full",
        "note": "Free tier: prompts may be used by Google to improve its products.",
    },
    "groq": {
        "name": "Groq",
        "base": "https://api.groq.com/openai/v1",
        "key": "GROQ_API_KEY",
        "signup": "https://console.groq.com/keys",
        "prefer": [r"^openai/gpt-oss-120b$", r"^llama-3\.3-70b-versatile$", r"gpt-oss", r"llama-?[34]"],
        "tools": "core",   # small tokens-per-minute limits on the free tier
        "note": "Free tier: limited requests per minute and per day.",
    },
    "openrouter": {
        "name": "OpenRouter (free models)",
        "base": "https://openrouter.ai/api/v1",
        "key": "OPENROUTER_API_KEY",
        "signup": "https://openrouter.ai/keys",
        # Picks a free model that supports tool calling; never a paid one.
        "model": "openrouter/free",
        "tools": "core",
        "note": "Free models only. They can be slow at busy times.",
    },
    "mistral": {
        "name": "Mistral",
        "base": "https://api.mistral.ai/v1",
        "key": "MISTRAL_API_KEY",
        "signup": "https://console.mistral.ai/api-keys",
        "model": "mistral-small-latest",
        "tools": "core",
        "note": "Free Experiment plan: limited requests per minute.",
    },
    "nvidia": {
        "name": "NVIDIA NIM",
        "base": "https://integrate.api.nvidia.com/v1",
        "key": "NVIDIA_API_KEY",
        "signup": "https://build.nvidia.com/settings/api-keys",
        # NVIDIA retires models often (Llama 3.3 70B is gone), so pick from the live list:
        # Nemotron Super (about 1 s, calls tools), then Mistral Large, then Nemotron Ultra.
        "prefer": [r"^nvidia/nemotron-[\d.]+-super", r"^mistralai/mistral-large", r"^nvidia/nemotron-[\d.]+-ultra",
                   r"llama-3\.3-70b-instruct$"],
        "tools": "core",
        "note": "Free developer access, about 40 requests a minute; for personal and test use.",
    },
    "cloudflare": {
        "name": "Cloudflare Workers AI",
        "base": "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
        "key": "CLOUDFLARE_API_TOKEN",
        "account": "CLOUDFLARE_ACCOUNT_ID",
        "signup": "https://dash.cloudflare.com/profile/api-tokens",
        "model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "tools": "core",
        "note": "Daily free allowance. Sign in on the Cloudflare panel, or enter ACCOUNT_ID:API_TOKEN "
                "(token with Workers AI read access).",
    },
}

_models = {}          # provider id -> model name found in its list
_cooldown = {}        # provider id -> time.time() until which it is skipped
_lock = threading.Lock()


class ProviderError(Exception):
    """This provider can't answer right now; try the next one."""

    def __init__(self, provider, reason, retry_after=0):
        super().__init__(f"{PROVIDERS[provider]['name']}: {reason}")
        self.provider, self.reason = provider, reason
        if retry_after:
            with _lock:
                _cooldown[provider] = time.time() + retry_after


# -- keys -----------------------------------------------------------------

def has_key(provider):
    p = PROVIDERS[provider]
    if bool(os.environ.get(p["key"])) and (not p.get("account") or bool(os.environ.get(p["account"]))):
        return True
    # Cloudflare also works through the Pi's own Cloudflare sign-in (the Cloudflare panel).
    return provider == "cloudflare" and cloudflare.signed_in_quick()


def _base(provider):
    p = PROVIDERS[provider]
    if p.get("account"):
        account = os.environ.get(p["account"]) or (cloudflare.account_id() if provider == "cloudflare" else "")
        return p["base"].replace("{account}", account)
    return p["base"]


def _key(provider):
    key = os.environ.get(PROVIDERS[provider]["key"])
    if not key and provider == "cloudflare" and cloudflare.signed_in_quick():
        try:
            key = cloudflare.token()
        except (RuntimeError, OSError, ValueError) as exc:
            raise ProviderError(provider, f"Cloudflare sign-in: {exc}", 600) from exc
    return key


def cooling_down(provider):
    with _lock:
        return _cooldown.get(provider, 0) > time.time()


def save_key(provider, key):
    """Store (or with key=None remove) a provider's key in the 0600 env file."""
    if provider not in PROVIDERS:
        raise ValueError("Unknown provider.")
    p = PROVIDERS[provider]
    values = {p["key"]: None}
    if p.get("account"):
        values[p["account"]] = None
    if key is not None:
        key = str(key).strip()
        if p.get("account"):
            account, _, token = key.partition(":")
            if not re.fullmatch(r"[0-9a-f]{32}", account) or not KEY_RE.match(token):
                raise ValueError("Enter it as ACCOUNT_ID:API_TOKEN (the account ID is 32 hex characters).")
            values = {p["account"]: account, p["key"]: token}
        elif not KEY_RE.match(key):
            raise ValueError("That doesn't look like an API key.")
        else:
            values[p["key"]] = key
    try:
        lines = ENV_FILE.read_text().splitlines()
    except OSError:
        lines = []
    lines = [ln for ln in lines if ln.split("=", 1)[0].removeprefix("export ").strip() not in values]
    for var, value in values.items():
        if value is not None:
            lines.append(f"{var}={value}")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ENV_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(tmp, ENV_FILE)
    os.chmod(ENV_FILE, 0o600)
    for var, value in values.items():
        if value is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = value
    with _lock:
        _models.pop(provider, None)
        _cooldown.pop(provider, None)


# -- HTTP -------------------------------------------------------------------

def _request(provider, path, body=None, timeout=60):
    key = _key(provider)
    if not key:
        raise ProviderError(provider, "no API key")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "PiDeck"}
    if provider == "openrouter":
        headers["X-Title"] = "JARVIS on Raspberry Pi"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_base(provider) + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
            if path == "/chat/completions":
                tokens = (data.get("usage") or {}).get("total_tokens", 0) if isinstance(data, dict) else 0
                usage.record(provider, tokens, resp.headers)
            return data
    except urllib.error.HTTPError as exc:
        if provider == "cloudflare" and exc.code in (401, 403):
            cloudflare.forget_cache()        # a stale sign-in token: ask wrangler for a fresh one next time
        if path == "/chat/completions":
            usage.record(provider, headers=exc.headers, limited=exc.code == 429)
        detail = ""
        try:
            detail = json.load(exc).get("error", {})
            detail = detail.get("message", "") if isinstance(detail, dict) else str(detail)
        except (ValueError, AttributeError, OSError):
            pass
        retry = 0
        if exc.code == 429:
            try:
                retry = int(float(exc.headers.get("Retry-After") or 60))
            except ValueError:
                retry = 60
        elif exc.code in (401, 403):
            retry = 3600     # a bad key won't fix itself
        elif exc.code >= 500:
            retry = 120
        reason = {401: "the key was rejected", 403: "access denied", 404: "model not found",
                  429: "rate limit reached"}.get(exc.code, f"HTTP {exc.code}")
        raise ProviderError(provider, f"{reason}{': ' + detail[:160] if detail else ''}", retry) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ProviderError(provider, f"unreachable ({exc})", 60) from exc


def model_for(provider):
    """The model to use: the settings override, the fixed one, or the best in its list."""
    override = (load_settings()["ai"].get("provider_models") or {}).get(provider)
    if override:
        return override
    p = PROVIDERS[provider]
    if p.get("model"):
        return p["model"]
    with _lock:
        if provider in _models:
            return _models[provider]
    listing = _request(provider, "/models", timeout=15)
    names = [m.get("id", "").removeprefix("models/") for m in listing.get("data", [])]
    for pattern in p["prefer"]:
        found = [n for n in names if re.search(pattern, n)]
        if found:
            # Highest version number first (gemini-3.6-flash over gemini-2.5-flash).
            found.sort(key=lambda n: [int(x) for x in re.findall(r"\d+", n)] or [0], reverse=True)
            with _lock:
                _models[provider] = found[0]
            return found[0]
    raise ProviderError(provider, "no suitable model in its list", 3600)


def status():
    ai = load_settings()["ai"]
    out = []
    for pid, p in PROVIDERS.items():
        out.append({
            "id": pid, "name": p["name"], "signup": p["signup"], "note": p["note"],
            "has_key": has_key(pid), "in_chain": pid in ai.get("chain", []),
            "via": ("Cloudflare sign-in" if pid == "cloudflare" and not os.environ.get(p["key"])
                    and has_key(pid) else None),
            "cooling_down": cooling_down(pid),
            "model": (ai.get("provider_models") or {}).get(pid) or p.get("model") or _models.get(pid),
        })
    return out


def test(provider):
    """One tiny request, to check a key. Returns the model that answered."""
    model = model_for(provider)
    _request(provider, "/chat/completions", {
        "model": model, "max_tokens": 5, "messages": [{"role": "user", "content": "Reply with OK."}],
    }, timeout=30)
    return model


# -- the agent backend --------------------------------------------------------

def tool_specs(which):
    chosen = tools.TOOLS if which == "full" else [t for t in tools.TOOLS if t["name"] in tools.LOCAL_TOOLS]
    return [{"type": "function", "function": {
        "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
    }} for t in chosen]


class CompatBackend:
    """A chat on one OpenAI-compatible provider; same interface as the others in agent.py."""

    def __init__(self, provider, system, transcript=()):
        self.provider = provider
        self.name = provider
        self.model = model_for(provider)
        self.tools = tool_specs(PROVIDERS[provider]["tools"])
        self.brief = False            # a spoken question: keep the answer short
        self.messages = [{"role": "system", "content": system}]
        for role, text in transcript:
            self.messages.append({"role": role, "content": text})

    def add_user_text(self, text):
        self.messages.append({"role": "user", "content": text})

    def step(self):
        data = _request(self.provider, "/chat/completions", {
            "model": self.model, "messages": self.messages, "tools": self.tools,
            "tool_choice": "auto", "max_tokens": 800 if self.brief else 1500, "temperature": 0.4,
        })
        try:
            choice = data["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(self.provider, "an empty answer", 30) from exc
        calls = []
        kept = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = None
            cid = call.get("id") or uuid.uuid4().hex
            kept.append({"id": cid, "type": "function",
                         "function": {"name": fn.get("name", ""), "arguments": fn.get("arguments") or "{}"}})
            calls.append((cid, fn.get("name", ""), args))
        entry = {"role": "assistant", "content": message.get("content") or ""}
        if kept:
            entry["tool_calls"] = kept
        self.messages.append(entry)
        bad = [(cid, name) for cid, name, args in calls if not isinstance(args, dict)]
        if bad or (choice.get("finish_reason") == "length" and calls):
            # Cut-off or malformed tool input: answer with an error instead of running it.
            self.add_tool_results([(cid, "This tool call's input was incomplete. Try again.", True)
                                   for cid, _, _ in calls])
            return message.get("content") or "", [], False
        return message.get("content") or "", calls, False

    def add_tool_results(self, results):
        for cid, out, _err in results:
            self.messages.append({"role": "tool", "tool_call_id": cid, "content": out})

