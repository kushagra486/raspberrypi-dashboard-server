"""Tools the agent can use on the Pi, and which of them need the user's approval."""

import json
import re
import shutil
import subprocess
from pathlib import Path

from . import apps, desktop, models, phone, storage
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
    # -- computer control --
    {
        "name": "open_url",
        "description": "Open a web page (http/https) in the browser on the Pi's screen.",
        "input_schema": _obj({"url": {"type": "string"}}, ["url"]),
    },
    {
        "name": "open_path",
        "description": "Open a file or folder from the home folder or an external drive with its default app.",
        "input_schema": _obj({"path": {"type": "string"}}, ["path"]),
    },
    {
        "name": "volume",
        "description": "Get or set the speaker volume. Omit both fields to just read it.",
        "input_schema": _obj({
            "level": {"type": "integer", "minimum": 0, "maximum": 100},
            "mute": {"type": "boolean"},
        }),
    },
    {
        "name": "list_processes",
        "description": "The programs using the most CPU and memory right now, with their process ids.",
        "input_schema": _obj({"limit": {"type": "integer", "minimum": 1, "maximum": 30}}),
    },
    {
        "name": "kill_process",
        "description": "Stop one of the user's programs by process id. Needs the user's approval.",
        "input_schema": _obj({"pid": {"type": "integer"}, "reason": {"type": "string"}}, ["pid", "reason"]),
    },
    {
        "name": "type_text",
        "description": "Type text into whatever window has focus on the Pi's screen. Needs the user's approval.",
        "input_schema": _obj({"text": {"type": "string"}, "reason": {"type": "string"}}, ["text", "reason"]),
    },
    {
        "name": "power",
        "description": "Reboot, power off or suspend the Pi. Needs the user's approval.",
        "input_schema": _obj({"action": {"type": "string", "enum": ["reboot", "poweroff", "suspend"]}}, ["action"]),
    },
    {
        "name": "wifi_status",
        "description": "Which Wi-Fi network the Pi is on, signal strength, and other networks in range.",
        "input_schema": _obj(),
    },
    {
        "name": "startup_items",
        "description": "Services and apps that start automatically at boot or login.",
        "input_schema": _obj(),
    },
    {
        "name": "disable_service",
        "description": "Stop a systemd service and keep it from starting at boot. Needs the user's approval.",
        "input_schema": _obj({"name": {"type": "string"}, "reason": {"type": "string"}}, ["name", "reason"]),
    },
    # -- storage --
    {
        "name": "list_drives",
        "description": "Drives and partitions: size, free space, and USB drives that are plugged in but not mounted.",
        "input_schema": _obj(),
    },
    {
        "name": "mount_drive",
        "description": "Mount (or unmount) a drive partition such as /dev/sda1 so its files can be used.",
        "input_schema": _obj({"device": {"type": "string"}, "unmount": {"type": "boolean"}}, ["device"]),
    },
    {
        "name": "scan_storage",
        "description": (
            "Index the files in a folder (default: home) to learn what is using space. Runs in the background; "
            "call storage_report a little later."
        ),
        "input_schema": _obj({"path": {"type": "string"}}),
    },
    {
        "name": "storage_report",
        "description": (
            "Results of the last scan: space by file type and folder, largest files, coding projects, "
            "plus system space (apt cache, logs) and the biggest installed software."
        ),
        "input_schema": _obj(),
    },
    {
        "name": "cleanup_suggestions",
        "description": (
            "Things that could be cleaned up, with ids and sizes: caches, trash, old downloads, duplicates, "
            "build output in old projects, large unused files, empty folders, broken links. Changes nothing."
        ),
        "input_schema": _obj(),
    },
    {
        "name": "clean_up",
        "description": (
            "Carry out cleanup suggestions by id (from cleanup_suggestions). Personal files go to the Trash; "
            "caches and build output are deleted. Needs the user's approval."
        ),
        "input_schema": _obj({"ids": {"type": "array", "items": {"type": "string"}}}, ["ids"]),
    },
    {
        "name": "organize_folder",
        "description": (
            "Plan how to sort the loose files in a folder (e.g. ~/Downloads) by type. mode 'library' moves them "
            "to ~/Videos, ~/Music, ~/Pictures, ~/Documents; 'subfolders' makes type folders inside it. "
            "Returns a plan id and the moves; changes nothing."
        ),
        "input_schema": _obj({
            "path": {"type": "string"},
            "mode": {"type": "string", "enum": ["library", "subfolders"]},
        }, ["path"]),
    },
    {
        "name": "apply_organize",
        "description": "Carry out a plan from organize_folder. Can be undone. Needs the user's approval.",
        "input_schema": _obj({"plan": {"type": "string"}, "summary": {"type": "string"}}, ["plan", "summary"]),
    },
    {
        "name": "describe_folder",
        "description": "What a folder holds: file types, sizes, names, and the start of a few text files.",
        "input_schema": _obj({"path": {"type": "string"}}, ["path"]),
    },
    {
        "name": "read_file",
        "description": "The start of a text file (up to 4000 bytes). Key files and private settings are refused.",
        "input_schema": _obj({"path": {"type": "string"}}, ["path"]),
    },
    # -- phone --
    {
        "name": "phone_status",
        "description": (
            "Status of the user's Android phone(s): battery, notifications (KDE Connect), and what the NØVA app "
            "last reported (Wi-Fi, music, weather, next event, timers, reminders, notifications)."
        ),
        "input_schema": _obj(),
    },
    {
        "name": "phone_action",
        "description": "Ping or ring (find) a phone paired with KDE Connect, or send it a link. Needs the device id from phone_status.",
        "input_schema": _obj({
            "device": {"type": "string"},
            "action": {"type": "string", "enum": ["ping", "ring", "share"]},
            "url": {"type": "string", "description": "For share: an http(s) link."},
        }, ["device", "action"]),
    },
    # -- local models --
    {
        "name": "ask_local_model",
        "description": (
            "Hand a self-contained task to one of the small AI models on the Pi: 'code' for scripts and code, "
            "'quick' for short summaries, 'files' for describing files. Useful offline."
        ),
        "input_schema": _obj({
            "role": {"type": "string", "enum": ["quick", "code", "files"]},
            "prompt": {"type": "string"},
        }, ["role", "prompt"]),
    },
]

TOOL_NAMES = {t["name"] for t in TOOLS}


ALWAYS_APPROVE = {"run_command", "kill_process", "type_text", "power", "disable_service", "clean_up", "apply_organize"}


def needs_approval(name, args):
    if name in ALWAYS_APPROVE:
        return True
    if name == "run_maintenance":
        return bool(args.get("apply"))
    return False


def describe(name, args):
    """One line shown on the approval card."""
    if name == "run_command":
        return args.get("command", "")
    if name == "clean_up":
        items = [storage._findings.get(i) for i in args.get("ids", [])]
        lines = [f"{it['title']} ({storage.human(it['bytes'])})" for it in items if it]
        return "Clean up:\n" + "\n".join(lines or ["(nothing known; ask for fresh suggestions)"])
    if name == "apply_organize":
        moves = storage._plans.get(args.get("plan"), [])
        return f"Move {len(moves)} files: {args.get('summary', '')}"
    if name == "type_text":
        return f"Type into the focused window: {args.get('text', '')}"
    if name == "kill_process":
        return f"Stop process {args.get('pid')}"
    if name == "power":
        return f"systemctl {args.get('action')}"
    if name == "disable_service":
        return f"sudo systemctl disable --now {args.get('name')}"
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
    if name == "open_url":
        return desktop.open_url(args["url"])
    if name == "open_path":
        return desktop.open_path(args["path"])
    if name == "volume":
        return desktop.volume(args.get("level"), args.get("mute"))
    if name == "list_processes":
        return json.dumps(desktop.processes(min(int(args.get("limit") or 10), 30)))
    if name == "kill_process":
        return desktop.kill_process(args["pid"])
    if name == "type_text":
        return desktop.type_text(args["text"])
    if name == "power":
        return desktop.power(args["action"])
    if name == "wifi_status":
        return desktop.wifi()
    if name == "startup_items":
        return json.dumps(desktop.startup_items())
    if name == "disable_service":
        return desktop.disable_service(args["name"])
    if name == "list_drives":
        return json.dumps([{**d, **{k: storage.human(d[k]) for k in ("total", "used", "free") if k in d}}
                           for d in storage.drives()])
    if name == "mount_drive":
        return storage.mount(args["device"], bool(args.get("unmount")))
    if name == "scan_storage":
        state = storage.scanner.start(args.get("path"))
        return f"Scanning {state['root']} in the background. Check storage_report in a minute."
    if name == "storage_report":
        report = storage.summary()
        scan = storage.scanner.status()
        if not report.get("scanned"):
            return "No scan yet. " + ("A scan is running." if scan["running"] else "Call scan_storage first.")
        report["scan_status"] = scan["phase"]
        report["system"] = {k: (storage.human(v) if k != "autoremovable_packages" else v)
                            for k, v in storage.system_usage().items()}
        report["software"] = [f"{p['name']} {storage.human(p['bytes'])}" for p in storage.packages(15)]
        return json.dumps(report, default=str)[:OUTPUT_LIMIT]
    if name == "cleanup_suggestions":
        items = storage.findings()
        return json.dumps([{"id": f["id"], "title": f["title"], "size": storage.human(f["bytes"]),
                            "detail": f["detail"], "items": len(f["paths"])} for f in items])[:OUTPUT_LIMIT]
    if name == "clean_up":
        freed, done, errors = storage.clean(args["ids"])
        return f"Freed about {storage.human(freed)}. Done: {', '.join(done) or 'nothing'}." + (
            f" Problems: {'; '.join(errors)}" if errors else "")
    if name == "organize_folder":
        plan = storage.organize_plan(args["path"], args.get("mode") or "library")
        return json.dumps(plan)[:OUTPUT_LIMIT]
    if name == "apply_organize":
        done = storage.apply_plan(args["plan"])
        return f"Moved {len(done)} files. The launcher's Storage panel can undo this."
    if name == "describe_folder":
        return storage.folder_digest(args["path"])[:OUTPUT_LIMIT]
    if name == "read_file":
        return json.dumps(storage.peek(args["path"]))
    if name == "phone_status":
        return phone.summary_text()[:OUTPUT_LIMIT]
    if name == "phone_action":
        return phone.kde_action(args["device"], args["action"], args.get("url"))
    if name == "ask_local_model":
        return models.ask(args["role"], args["prompt"])[:OUTPUT_LIMIT]
    raise AssertionError(name)
