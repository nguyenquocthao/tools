# SPDX-License-Identifier: AGPL-3.0-only
"""Keep a list of the commands that were run, in commands.log."""

from datetime import datetime
import os
from pathlib import Path
import shlex
import sys

LOG = Path(__file__).with_name("commands.log")
LOGGED = "MISTRIA_COMMAND_LOGGED"


def log_command(path=LOG):
    """Add this process's command line, as typed. A failure never stops the command."""
    # use_game_python reruns a command in the same process, which is still one command.
    process = str(os.getpid())
    if os.environ.get(LOGGED) == process:
        return
    os.environ[LOGGED] = process
    try:
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as log:
            log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {shlex.join(sys.orig_argv)}\n")
    except OSError as exc:
        print(f"Command not logged: {exc}", file=sys.stderr)
