"""Which client roles count as a person's own user interface, and which of them may administer.

One definition, imported by every request surface the dashboard uses, so a new UI role cannot be
granted in one module and forgotten in the next.

Two tiers, because a paired device is not the machine Nox runs on. A phone can be lost in the
home network, so it gets what a person uses day to day - talking, the day and its reminders, the
lights and scenes of the house, approving or discarding a plan, answering a permission prompt
once, the kill switch - but nothing that changes how Nox is set up or what it may do later:
settings, secrets, privacy, the mode (and with it the tool profile), resuming after the kill
switch, presets that start programs, what Nox remembers about its person, clips, extensions,
pairing without the PIN. Those stay with the shell and the dashboard on this machine
(`LOCAL_UI_ROLES`). The exact device surface is pinned by `tests/integration/test_lan.py`.

`remote` (the Telegram companion) and `pet` are no UI roles at all; they have their own, much
narrower surfaces. Neither is `node` (`nox node` on another PC): it never reaches the hub, may send
only `nox.node.wire.protocol.NODE_TO_CORE` on its own listener, and never answers a prompt.
"""

from __future__ import annotations

__all__ = [
    "CONFIRMING_ROLES",
    "DEVICE_ROLE",
    "LOCAL_UI_ROLES",
    "NODE_ROLE",
    "UI_ROLES",
    "is_owner_role",
]

DEVICE_ROLE = "device"
NODE_ROLE = "node"

#: The desktop shell and the dashboard on this machine: everything, administration included.
LOCAL_UI_ROLES: tuple[str, ...] = ("shell", "dashboard")

#: Day-to-day surfaces: the local UIs and a paired device in the home network.
UI_ROLES: tuple[str, ...] = (*LOCAL_UI_ROLES, DEVICE_ROLE)

#: Who may answer a permission prompt: everyone a person looks at. The first answer wins
#: (`DefaultPermissionEngine.reply`) and every client sees the outcome. A device's answer is never
#: remembered as a lasting grant (`CoreHandlers.permission_reply`).
CONFIRMING_ROLES: tuple[str, ...] = UI_ROLES


def is_owner_role(role: str) -> bool:
    """Whether `role` is the person at the computer Nox runs on (`LOCAL_UI_ROLES`).

    What a check, a provider or a plugin says in its own words - a path, a model name, an exception
    text - is shown to these roles only. A paired device sees the same views worded from the fixed
    health codes (`nox.core.health_reasons`): it can be lost in the home network.
    """
    return role in LOCAL_UI_ROLES
