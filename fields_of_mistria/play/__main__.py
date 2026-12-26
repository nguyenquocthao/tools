# SPDX-License-Identifier: AGPL-3.0-only
import sys

from ..checks import SessionError
from ..command_log import log_command
from .cli import run
from .session import use_game_python

if __name__ == "__main__":
    log_command()
    try:
        use_game_python("fields_of_mistria.play", sys.argv[1:])
    except SessionError:
        pass  # Some commands, such as check-mail, work without these packages.
    sys.exit(run())
