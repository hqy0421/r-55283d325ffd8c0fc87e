"""Project state, current proofs and V1/V2 workbench persistence."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import tempfile

from .imposition import (
    KeepRange,
    PlanningConflict,
    Stock,
    normalize_capacities,
    plan,
    trim_fits,
)
from .manuscript import identifier, read_pages, substitute
from .proofs import Approval, current_approval, fingerprint


def atomic_write(path, payload):
    path = Path(path)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def read_keep_ranges(records):
    if not isinstance(records, (list, tuple)):
        raise ValueError("keep_together must be a list of page spans")
    return tuple(
        item if isinstance(item, KeepRange) else KeepRange.read(item)
        for item in records
    )


class Job:
    def __init__(self, name, pages, stock, capacities, keep_together=(), history=(), active=()):
        self.name = identifier(name, "job name")
        self.pages = pages
        self.stock = stock
        self.capacities = normalize_capacities(capacities)
        self.keep_together = read_keep_ranges(keep_together)
        self.layout = plan(pages, stock, self.capacities, self.keep_together)
        self.history = tuple(history)
        self.active = frozenset(active)
        evidence = {approval.digest for approval in self.history}
        available = {fingerprint(signature) for signature in self.layout}
        if not self.active <= evidence & available:
            raise ValueError("Active approvals must match the current layout and its history")

    @property
    def capacity(self):
        """The length used when every signature shares one size (V1 compatibility)."""

        return self.capacities[0] if len(self.capacities) == 1 else None

    @classmethod
    def read(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if type(data.get("format")) is not int or data["format"] not in (1, 2):
            raise ValueError("Unsupported FolioImpose project format")
        if data["format"] == 1:
            capacities = (data["capacity"],)
            keep_together = ()
        else:
            capacities = data["capacities"]
            keep_together = read_keep_ranges(data.get("keep_together", []))
        return cls(
            data["name"], read_pages(data["pages"]), Stock.read(data["stock"]),
            capacities, keep_together,
            (Approval.read(item) for item in data["history"]), data["active"],
        )

    def record(self):
        return {
            "format": 2, "name": self.name, "pages": [page.record() for page in self.pages],
            "stock": asdict(self.stock), "capacities": list(self.capacities),
            "keep_together": [keep.record() for keep in self.keep_together],
            "history": [approval.record() for approval in self.history],
            "active": sorted(self.active),
        }

    def save(self, path):
        atomic_write(path, (json.dumps(self.record(), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def replan(self, pages, stock, capacities=None, keep_together=None):
        capacities = self.capacities if capacities is None else capacities
        keep_together = self.keep_together if keep_together is None else keep_together
        try:
            layout = plan(pages, stock, capacities, keep_together, previous=self.layout)
        except PlanningConflict:
            # The prior imposition stays reviewable, signable and releasable.
            raise
        active = self.active & {fingerprint(signature) for signature in layout}
        self.pages, self.stock = pages, stock
        self.capacities = normalize_capacities(capacities)
        self.keep_together = read_keep_ranges(keep_together)
        self.layout, self.active = layout, active

    def replace_page(self, target, replacement):
        self.replan(substitute(self.pages, target, replacement), self.stock)

    def insert_pages(self, after_id, additions):
        additions = tuple(additions)
        if not additions:
            raise ValueError("Select at least one page to insert")
        existing = {page.id for page in self.pages}
        duplicates = {page.id for page in additions} & existing
        if duplicates:
            raise ValueError(f"Inserted page ID already present: {sorted(duplicates)[0]}")
        if after_id is None:
            index = len(self.pages)
        else:
            try:
                index = next(pos for pos, page in enumerate(self.pages) if page.id == after_id) + 1
            except StopIteration:
                raise ValueError(f"No logical page {after_id}")
        self.replan(self.pages[:index] + additions + self.pages[index:], self.stock)

    def configure(self, stock, capacities, keep_together=None):
        self.replan(self.pages, stock, capacities, keep_together)

    def signature_number_for(self, page_number):
        for signature in self.layout:
            if signature.first <= page_number < signature.first + signature.capacity:
                return signature.number
        raise ValueError("Logical page is outside the current imposition")

    def sign(self, number, signer):
        if not 1 <= number <= len(self.layout):
            raise ValueError("Unknown signature number")
        signature = self.layout[number - 1]
        if any(not trim_fits(p, signature.stock) for sheet in signature.sheets for p in (*sheet.front, *sheet.back)):
            raise ValueError("Resolve trim violations before signing")
        approval = Approval.sign(signature, signer)
        self.history += (approval,)
        self.active |= {approval.digest}
        return approval

    def approval_for(self, signature):
        if fingerprint(signature) in self.active:
            return current_approval(signature, self.history)
        return None
