# SPDX-License-Identifier: AGPL-3.0-only
"""Report inbox status from an existing save without opening the game."""

from ..checks import RouteError
from .files import existing_save


def check_mail(path):
    save = existing_save(path, note="pass an existing game save with --save")
    player = save.read().get("player")
    inbox = player.get("inbox") if isinstance(player, dict) else None
    if not isinstance(inbox, list):
        raise RouteError("Save has no supported player inbox; mail status is unknown")

    unread = []
    for item in inbox:
        if (not isinstance(item, dict) or type(item.get("read")) is not bool
                or not isinstance(item.get("path"), str) or not item["path"]):
            raise RouteError("Save has an unsupported inbox entry; mail status is unknown")
        if not item["read"]:
            unread.append(item["path"])
    return "\n".join([f"{len(unread)} unread / {len(inbox)} total in {path.name} (last saved state)",
                      *(f"- {name}" for name in unread)])
