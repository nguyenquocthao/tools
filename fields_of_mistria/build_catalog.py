# SPDX-License-Identifier: AGPL-3.0-only
"""Build saves/catalog.json from a local checkout of the upstream tracker."""

import argparse
import json
from pathlib import Path

from .command_log import log_command

CATALOG = Path(__file__).with_name("saves") / "catalog.json"


def build(source: Path, revision: str) -> str:
    def read(name):
        # These files are JSON assigned to a JavaScript variable, not scripts to run.
        text = (source / "json" / f"{name}.json.js").read_text(encoding="utf-8-sig")
        return json.loads(text.split("=", 1)[1].strip().removesuffix(";"))

    tabs, items, config = read("tabs"), read("items"), read("build")
    names = {}
    categories = {}
    for tab in config["tabsOrder"]:
        if tab not in tabs:  # perks_disabled is an overlay on the perks tab.
            continue
        definition = tabs[tab]
        groups = []
        for category, data in definition["categories"].items():
            for subgroup in data["subcategories"].values():
                ids = subgroup["items"]
                group = data["info"]["name"]
                if name := subgroup["info"].get("name"):
                    group += f" / {name}"
                prefix = f"{category}_" if tab in {"gifts", "dates"} else ""
                groups.append([group, prefix, ids])
                names.update((key, items[key]["name"]) for key in ids)
        if tab == "almanac" and {key for _, _, ids in groups for key in ids} != set(config["almanacItems"]):
            raise ValueError("upstream almanac catalog and save import keys no longer match")
        categories[tab] = {"name": definition["info"]["name"], "groups": groups}

    def dump(value):
        return json.dumps(value, ensure_ascii=False)

    # Keep each group and item label on its own line for compact, reviewable diffs.
    meta = {
        "upstream_revision": revision,
        "version": config["version"],
        "date_photos": tabs["dates"]["info"]["photo_items"],
    }
    lines = ["{", *(f"  {dump(k)}: {dump(v)}," for k, v in meta.items()), '  "categories": {']
    for key, category in categories.items():
        lines.extend((f"    {dump(key)}: {{", f'      "name": {dump(category["name"])},', '      "groups": ['))
        groups = [f"        {dump(group)}" for group in category["groups"]]
        lines.extend((",\n".join(groups), "      ]", "    },"))
    lines[-1] = lines[-1].removesuffix(",")
    lines.extend(("  },", '  "names": {'))
    lines.append(",\n".join(f"    {dump(key)}: {dump(names[key])}" for key in sorted(names)))
    lines.extend(("  }", "}", ""))
    return "\n".join(lines)


if __name__ == "__main__":
    log_command()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path, help="extracted checkout containing upstream json/ files")
    parser.add_argument("revision", help="Git commit of that checkout, for attribution")
    args = parser.parse_args()
    CATALOG.write_text(build(args.upstream, args.revision), encoding="utf-8", newline="\n")
