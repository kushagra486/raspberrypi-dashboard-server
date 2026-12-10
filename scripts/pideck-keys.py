#!/usr/bin/env python3
"""Add PiDeck's abort key to a labwc rc.xml: Super+Escape and Ctrl+Alt+Escape run
scripts/pideck-abort.sh. Keeps labwc's default shortcuts (<default />) when the
file had no keyboard section of its own. Safe to run again: it changes nothing
once the keys are there.

    pideck-keys.py RC_XML ABORT_SCRIPT
"""

import sys
from xml.sax.saxutils import quoteattr

KEYS = ("W-Escape", "C-A-Escape")


def add_abort_keys(xml, script):
    if "pideck-abort" in xml:
        return xml
    binds = "".join(f'\n    <keybind key="{k}"><action name="Execute" command={quoteattr(script)} /></keybind>'
                    for k in KEYS)
    if "<keyboard>" in xml:
        return xml.replace("<keyboard>", "<keyboard>" + binds, 1)
    if "<keyboard/>" in xml or "<keyboard />" in xml:
        return xml.replace("<keyboard/>", "<keyboard>\n    <default />" + binds + "\n  </keyboard>", 1) \
                  .replace("<keyboard />", "<keyboard>\n    <default />" + binds + "\n  </keyboard>", 1)
    if "</openbox_config>" in xml:
        return xml.replace("</openbox_config>",
                           "  <keyboard>\n    <default />" + binds + "\n  </keyboard>\n</openbox_config>", 1)
    raise ValueError("not a labwc rc.xml")


if __name__ == "__main__":
    path, script = sys.argv[1], sys.argv[2]
    try:
        with open(path) as f:
            text = f.read()
    except FileNotFoundError:
        text = '<?xml version="1.0"?>\n<openbox_config xmlns="http://openbox.org/3.4/rc">\n</openbox_config>\n'
    new = add_abort_keys(text, script)
    if new != text:
        with open(path, "w") as f:
            f.write(new)
        print(f"Added the abort key to {path}")
