# SPDX-License-Identifier: AGPL-3.0-only
"""Look up rules and values in installed Fields of Mistria data, read-only."""

import argparse
from fnmatch import fnmatchcase
from itertools import islice
import json
from pathlib import Path, PurePosixPath
import re
import sys
from zipfile import BadZipFile

from .checks import MistriaError
from .command_log import log_command
from .saves.files import existing_save
from .steam import open_assets

DEFAULT_ROOTS = ("data_files/", "fiddle/", "gml/", "localization/", "mist_scripts/")
TEXT_EXTENSIONS = {".gml", ".json", ".mist", ".tmx", ".toml", ".tsx", ".tx", ".txt", ".xml"}
MAX_MEMBER_BYTES = 8 * 1024 * 1024


def is_text(name):
    path = PurePosixPath(name)
    return path.suffix.casefold() in TEXT_EXTENSIONS and not any(
        part.casefold().startswith(".env") for part in path.parts
    )


def members(names, path_glob):
    if path_glob is None:
        selected = (name for name in names if name.startswith(DEFAULT_ROOTS))
    else:
        pattern = path_glob.casefold()
        selected = (name for name in names if fnmatchcase(name.casefold(), pattern))
    return sorted(name for name in selected if is_text(name))


def resolve_member(names, target):
    if target in names and is_text(target):
        return target
    key = target.casefold()
    matches = sorted(name for name in names if is_text(name) and (
        name.casefold() == key or name.rsplit("/", 1)[-1].casefold() == key
    ))
    if len(matches) == 1:
        return matches[0]
    if matches:
        options = ", ".join(matches[:5]) + (", …" if len(matches) > 5 else "")
        raise MistriaError(f"ambiguous member {target!r}; use a full path: {options}")
    raise MistriaError(f"text member not found: {target!r}; try files to find its path")


def read_text(archive, name):
    if archive.getinfo(name).file_size > MAX_MEMBER_BYTES:
        raise MistriaError(f"game file exceeds the {MAX_MEMBER_BYTES // (1024 * 1024)} MiB read limit: {name}")
    return archive.read(name).decode("utf-8-sig")


def search_lines(archive, names, pattern):
    for name in names:
        if archive.getinfo(name).file_size > MAX_MEMBER_BYTES:
            continue
        try:
            text = read_text(archive, name)
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            match = pattern.search(line)
            if match:
                start = max(0, match.start() - 60)
                end = min(len(line), start + 240)
                preview = ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")
                yield f"{name}:{number}: {preview}"


def print_limited(rows, limit):
    rows = iter(rows)
    first = next(rows, None)
    if first is None:
        print("No matches.", file=sys.stderr)
        return 1
    print(first)
    for row in islice(rows, limit - 1):
        print(row)
    if next(rows, None) is not None:
        print("More results; raise --limit or narrow the search.", file=sys.stderr)
    return 0


def select_value(data, keys):
    for index, key in enumerate(keys):
        if isinstance(data, dict) and key in data:
            data = data[key]
        elif isinstance(data, list) and key.isascii() and key.isdecimal() and int(key) < len(data):
            data = data[int(key)]
        else:
            raise MistriaError(f"key or index not found: {' / '.join(keys[:index + 1])}")
    return data


def positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def line_range(text):
    start, _, end = text.partition(":")
    if not (start.isdecimal() and end.isdecimal() and 1 <= int(start) <= int(end)):
        raise argparse.ArgumentTypeError("expected START:END with 1 <= START <= END")
    return int(start), int(end)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="assets.zip or installed game directory (auto-detected by default)")
    commands = parser.add_subparsers(dest="command", required=True)
    files = commands.add_parser("files", help="list text members by filename")
    files.add_argument("name", nargs="?", default="", help="case-insensitive path substring")
    search = commands.add_parser("search", help="search game text by line")
    search.add_argument("query", help="case-insensitive literal text (or a regex with --regex)")
    search.add_argument("--regex", action="store_true")
    for command in (files, search):
        command.add_argument("--in", dest="path_glob", metavar="GLOB", help="case-insensitive archive path glob")
        command.add_argument("--limit", default=30, type=positive_int, help="maximum results (default: 30)")
    show = commands.add_parser("show", help="show numbered lines from one game file")
    show.add_argument("member", help="full member path or unique basename")
    show.add_argument("--lines", default=(1, 40), type=line_range, metavar="START:END", help="inclusive range (default: 1:40)")
    data = commands.add_parser("toml", help="read a tuning table or value as JSON (Python 3.11+)")
    data.add_argument("member", help="full TOML member path or unique basename")
    data.add_argument("key", nargs="*", help="one key or zero-based array index per path component")
    save = commands.add_parser("save", help="read a value from an explicit .sav file as JSON")
    save.add_argument("file", type=Path)
    save.add_argument("key", nargs="+", help="one key or zero-based array index per path component")
    args = parser.parse_args(argv)

    try:
        if args.command == "save":
            records = existing_save(args.file).read()
            print(json.dumps(select_value(records, args.key), ensure_ascii=False, indent=2))
            return 0

        archive = open_assets(args.archive)
        names = set(archive.namelist())
        if args.command in {"files", "search"}:
            names = members(names, args.path_glob)
            if args.command == "files":
                return print_limited((n for n in names if args.name.casefold() in n.casefold()), args.limit)
            pattern = re.compile(args.query if args.regex else re.escape(args.query), flags=re.IGNORECASE)
            return print_limited(search_lines(archive, names, pattern), args.limit)

        name = resolve_member(names, args.member)
        if args.command == "show":
            start, end = args.lines
            lines = read_text(archive, name).splitlines()
            if start > len(lines):
                raise MistriaError(f"{name} has only {len(lines)} lines")
            for number, line in enumerate(lines[start - 1:end], start):
                print(f"{name}:{number}: {line}")
        else:
            if not name.casefold().endswith(".toml"):
                raise MistriaError("toml requires a .toml member")
            try:
                import tomllib
            except ImportError:
                raise MistriaError("toml requires Python 3.11 or newer; use show for raw text") from None
            value = select_value(tomllib.loads(read_text(archive, name)), args.key)
            print(json.dumps(value, ensure_ascii=False, indent=2, default=str))
        return 0
    except (OSError, ValueError, BadZipFile, re.error) as exc:
        print(f"game_data: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    log_command()
    sys.exit(main())
