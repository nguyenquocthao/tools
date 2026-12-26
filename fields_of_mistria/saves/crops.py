# SPDX-License-Identifier: AGPL-3.0-only
"""List the crops planted on the farm when a game was saved."""

TILE = 8  # game pixels per saved coordinate; a crop covers 2 by 2 of them


def crop_centers(records):
    """Return each crop's center on the farm map, in game pixels."""
    objects = records["farm"]["object_list"]
    return sorted((round(item["top_left_x"] + 1) * TILE, round(item["top_left_y"] + 1) * TILE)
                  for item in objects if "stage" in item and "regrow_cycle" in item)
