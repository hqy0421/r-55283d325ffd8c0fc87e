"""Build samples/marsh-signature-mix.json: a format 2 mixed-length project."""

import json
import sys
from pathlib import Path

sys.path.insert(0, "/workspace")

from folioimpose.job import Job
from folioimpose.imposition import KeepRange, Stock
from folioimpose.manuscript import read_pages

TITLES = [
    "Marsh Tide Almanac", "How To Use This Book", "Survey Legend",
    "Reed Gate Chapter", "Black Post", "Numbered Stakes", "Low Tide Path",
    "Chapter Colophon", "Salt Meadow", "Footbridge", "Water Channels",
    "Field Record", "Station Index", "Back Endsheet",
]

pages = read_pages([
    {
        "id": f"p{index:02d}", "revision": "r1", "title": title,
        "lines": [f"Section text line for {title}"], "width": 135, "height": 200,
    }
    for index, title in enumerate(TITLES, start=1)
])

stock = Stock("Mill 425", 425, 301, 12, "long")
job = Job(
    "Marsh Tide Almanac", pages, stock, (4, 8, 12),
    (KeepRange("p04", "p09"),),
)

target = Path("/workspace/samples/marsh-signature-mix.json")
job.save(target)
print(json.dumps({
    "file": target.name,
    "capacities": job.capacities,
    "keep_together": [keep.record() for keep in job.keep_together],
    "layout": [(s.number, s.first, s.capacity) for s in job.layout],
}, indent=2))
