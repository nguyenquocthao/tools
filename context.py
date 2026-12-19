#!/usr/bin/env python3
"""Read bounded file excerpts and save command output without shell expansion."""
import argparse
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

def positive(value):
    n = int(value)
    if n <= 0:
        raise argparse.ArgumentTypeError('must be positive')
    return n


def seconds(value):
    n = float(value)
    if not math.isfinite(n) or n <= 0:
        raise argparse.ArgumentTypeError('must be finite and positive')
    return n


def read_excerpt(args):
    # readline(size) bounds memory even for a multi-megabyte single line.
    remaining = args.chars
    shown = 0
    truncated = False
    with args.file.open(encoding='utf-8', errors='replace') as stream:
        number = 0
        while True:
            piece = stream.readline(args.chars + 1)
            if not piece:
                break
            number += 1
            long_line = not piece.endswith('\n') and len(piece) == args.chars + 1
            if number >= args.start:
                if shown == args.lines or remaining <= 0:
                    truncated = True
                    break
                text = f'{number}: {piece.rstrip(chr(10))}\n'
                clipped = len(text) > remaining
                sys.stdout.write(text[:remaining])
                remaining -= min(len(text), remaining)
                shown += 1
                truncated |= long_line or clipped
                if clipped:
                    break
            if long_line:
                while piece and not piece.endswith('\n'):
                    piece = stream.readline(65536)
    if truncated:
        print('\n[truncated; use --start/--lines to narrow or increase --chars]')


def run_command(args):
    command = args.command
    if command and command[0] == '--':
        command = command[1:]
    if not command:
        raise ValueError('provide a command after --')
    args.log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=time.strftime('%Y%m%d-%H%M%S-'), suffix='.log', dir=args.log_dir)
    started = time.monotonic()
    reason = 'completed'
    with os.fdopen(fd, 'wb') as log:
        try:
            child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            log.write(str(error).encode())
            status = 127
            reason = 'launch failed'
        else:
            try:
                status = child.wait(timeout=args.timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                reason = 'timeout' if isinstance(error, subprocess.TimeoutExpired) else 'interrupted'
                # Kill only this command's process group, including descendants.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
                status = 124 if reason == 'timeout' else 130
    path = Path(name).resolve()
    size = path.stat().st_size
    print(f'{reason}; exit={status}; elapsed={time.monotonic()-started:.1f}s; bytes={size}; log={path}')
    with path.open('rb') as stream:
        stream.seek(max(0, size - args.chars * 4))
        tail = stream.read().decode('utf-8', errors='replace')
    if size > args.chars * 4 or len(tail) > args.chars:
        print(f'[truncated; last {args.chars} characters; full output in log]')
    print(tail[-args.chars:], end='' if tail.endswith('\n') else '\n')
    return status if status >= 0 else 128 - status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    read = sub.add_parser('read', help='bounded numbered excerpt of one file')
    read.add_argument('file', type=Path)
    read.add_argument('--start', type=positive, default=1)
    read.add_argument('--lines', type=positive, default=60)
    read.add_argument('--chars', type=positive, default=6000)
    run = sub.add_parser('run', help='wait for command, save full log, emit bounded final tail')
    run.add_argument('--log-dir', type=Path, default=Path('.task-logs'), help='directory for full logs (default: .task-logs in the working directory)')
    run.add_argument('--chars', type=positive, default=4000)
    run.add_argument('--timeout', type=seconds, help='optional seconds; kills command group on timeout')
    run.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.action == 'read':
            read_excerpt(args)
            return 0
        return run_command(args)
    except (OSError, ValueError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
