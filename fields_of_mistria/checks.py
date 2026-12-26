# SPDX-License-Identifier: AGPL-3.0-only
"""Errors, value checks, and the polling loop shared by every command."""

import time

POLL_INTERVAL = 0.25


class MistriaError(ValueError):
    """A check failed. Commands stop and report it rather than guessing."""


class SaveError(MistriaError):
    """A save is missing, incomplete, or in an unsupported format."""


class RouteError(MistriaError):
    """A profile, expected screen, or saved result was not verified."""


class WalkError(MistriaError):
    """A landmark or measured movement was not verified."""


class SessionError(MistriaError):
    """The private game session refused a request or did not respond."""


def natural(value, name, low=1, high=100_000):
    if type(value) is not int or not low <= value <= high:
        raise MistriaError(f"{name} must be an integer between {low} and {high}")
    return value


def sequence(value, length, label):
    if not isinstance(value, list) or len(value) != length:
        raise MistriaError(f"{label} must be a list of {length} values")
    return value


def seconds(value, lower, upper, label):
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise MistriaError(f"{label} must be between {lower} and {upper} seconds")
    return value


def polls(timeout, *, clock=time.monotonic, sleep=time.sleep, interval=POLL_INTERVAL):
    """Yield once per check: at least one, then more until the timeout passes.

    The loop body returns on success, so code after the loop handles a timeout.
    """
    yield
    deadline = clock() + timeout
    while clock() < deadline:
        sleep(interval)
        yield
