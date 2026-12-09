"""Tools the agent can use on the Pi, and which of them need the user's approval."""

import json
import re
import shutil
import subprocess
from pathlib import Path

from . import apps
from .config import load_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
MAINTAIN_SCRIPT = REPO_ROOT / "scripts" / "pi-maintain.sh"
OUTPUT_LIMIT = 8000
SERVICE_RE = re.compile(r"^[A-Za-z0-9@._-]{1,100}$")
GPIO_PINS = range(0, 28)


def _obj(properties=None, required=()):
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


TOOLS = [
    {
        "name": "get_system_stats",
        "description": "Current CPU temperature, CPU and memory use, disk use, uptime and network traffic of the Pi.",
        "input_schema": _obj(),
    },
    {
        "name": "list_apps",
        "description": "Apps the launcher knows about, with id, mode (watch/play/stream/ai/smart/system) and whether each is installed.",
        "input_schema": _obj(),
    },
    {
        "name": "launch_app",
        "description": "Open an app from the launcher catalog by its id, e.g. 'youtube', 'kodi', 'retroarch'.",
        "input_schema": _obj({"app_id": {"type": "string"}}, ["app_id"]),
    },
    {
        "name": "read_logs",
        "description": "Recent system log lines, optionally for one systemd unit.",
        "input_schema": _obj({
            "unit": {"type": "string", "description": "systemd unit name; omit for the whole system log"},
            "lines": {"type": "integer", "minimum": 1, "maximum": 300},
        }),
    },
    {
        "name": "service_status",
        "description": "Status of a systemd service.",
        "input_schema": _obj({"name": {"type": "string"}}, ["name"]),
    },
    {
        "name": "restart_service",
        "description": "Restart a systemd service.",
        "input_schema": _obj({"name": {"type": "string"}}, ["name"]),
    },
    {
        "name": "run_maintenance",
        "description": (
            "Update the Pi (packages, kernel, firmware) and clean up unneeded files. "
            "With apply=false it only previews. apply=true makes changes and needs the user's approval. "
            "extras=true also removes bundled desktop apps such as LibreOffice."
        ),
        "input_schema": _obj({
            "apply": {"type": "boolean"},
            "extras": {"type": "boolean"},
        }, ["apply"]),
    },
    {
        "name": "run_command",
        "description": (
            "Run a shell command on the Pi as the logged-in user. The user must approve every command, "
            "so explain why in `reason`. Prefer the specific tools when one fits."
        ),
        "input_schema": _obj({
            "command": {"type": "string"},
            "reason": {"type": "string"},
        }, ["command", "reason"]),
    },
    {
        "name": "list_gpio_devices",
        "description": "Devices the user has named on GPIO pins (lamps, relays, fans) and their current state.",
        "input_schema": _obj(),
    },
    {
        "name": "gpio_read",
        "description": "Read whether a GPIO pin (BCM numbering, 0-27) is high or low.",
        "input_schema": _obj({"pin": {"type": "integer", "minimum": 0, "maximum": 27}}, ["pin"]),
    },
    {
        "name": "gpio_write",
        "description": "Set a GPIO output pin (BCM numbering, 0-27) high (on) or low (off).",
        "input_schema": _obj({
            "pin": {"type": "integer", "minimum": 0, "maximum": 27},
            "on": {"type": "boolean"},
        }, ["pin", "on"]),
    },
]

TOOL_NAMES = {t["name"] for t in TOOLS}


def needs_approval(name, args):
    if name == "run_command":
        return True
    if name == "run_maintenance":
        return bool(args.get("apply"))
    return False


def describe(name, args):
    """One line shown on the approval card."""
    if name == "run_command":
        return args.get("command", "")
    if name == "run_maintenance":
        flags = " --apply" + (" --extras" if args.get("extras") else "")
        return f"sudo {MAINTAIN_SCRIPT.relative_to(REPO_ROOT)}{flags}"
    return f"{name} {json.dumps(args)}"


def _run(command, timeout=60, shell=False):
    try:
        proc = subprocess.run(
            command, shell=shell, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"Timed out after {timeout}s."
    except OSError as exc:
        return f"Couldn't run: {exc}"
    out = (proc.stdout + proc.stderr).strip()
    if len(out) > OUTPUT_LIMIT:
        out = out[:OUTPUT_LIMIT] + "\n…(output cut)"
    return f"exit code {proc.returncode}\n{out}" if out else f"exit code {proc.returncode}"


def _service(name):
    if not SERVICE_RE.match(name or ""):
        raise ValueError(f"Invalid service name: {name!r}")
    return name


def _pin(pin):
    if not isinstance(pin, int) or pin not in GPIO_PINS:
        raise ValueError("pin must be a BCM GPIO number from 0 to 27")
    return pin


def gpio_read(pin):
    if not shutil.which("pinctrl"):
        return None
    out = subprocess.run(["pinctrl", "get", str(_pin(pin))], capture_output=True, text=True).stdout
    match = re.search(r"\|\s*(hi|lo)", out)
    return None if not match else match.group(1) == "hi"


def gpio_write(pin, on):
    pin = _pin(pin)
    if not shutil.which("pinctrl"):
        raise RuntimeError("pinctrl not found (it ships with Raspberry Pi OS).")
    subprocess.run(
        ["pinctrl", "set", str(pin), "op", "dh" if on else "dl"],
        check=True, capture_output=True, text=True,
    )


def gpio_devices():
    devices = []
    for dev in load_settings()["gpio_devices"]:
        try:
            state = gpio_read(int(dev["pin"]))
        except (KeyError, ValueError, TypeError):
            continue
        devices.append({**dev, "on": state})
    return devices


def execute(name, args):
    """Run a tool and return text for the model. Raises on bad input."""
    if name not in TOOL_NAMES:
        raise ValueError(f"Unknown tool {name}")
    if name == "get_system_stats":
        from app import collect_stats
        return json.dumps(collect_stats())
    if name == "list_apps":
        return json.dumps([
            {k: a.get(k) for k in ("id", "name", "mode", "installed", "note")}
            for a in apps.load_catalog()
        ])
    if name == "launch_app":
        return apps.launch(str(args["app_id"]))[1]
    if name == "read_logs":
        lines = min(int(args.get("lines") or 50), 300)
        cmd = ["journalctl", "--no-pager", "-n", str(lines)]
        if args.get("unit"):
            cmd += ["-u", _service(args["unit"])]
        return _run(cmd)
    if name == "service_status":
        return _run(["systemctl", "status", "--no-pager", _service(args["name"])])
    if name == "restart_service":
        return _run(["sudo", "-n", "systemctl", "restart", _service(args["name"])])
    if name == "run_maintenance":
        cmd = ["sudo", "-n", str(MAINTAIN_SCRIPT)]
        if args.get("apply"):
            cmd.append("--apply")
        if args.get("extras"):
            cmd.append("--extras")
        return _run(cmd, timeout=3600)
    if name == "run_command":
        return _run(args["command"], timeout=120, shell=True)
    if name == "list_gpio_devices":
        return json.dumps(gpio_devices())
    if name == "gpio_read":
        state = gpio_read(args["pin"])
        return "unknown (pinctrl unavailable)" if state is None else ("high" if state else "low")
    if name == "gpio_write":
        gpio_write(args["pin"], bool(args["on"]))
        return f"GPIO {args['pin']} set {'high' if args['on'] else 'low'}."
    raise AssertionError(name)
