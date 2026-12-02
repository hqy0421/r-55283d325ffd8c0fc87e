"""Planning for nested, single-fold signatures with millimetre trim geometry."""

from dataclasses import asdict, dataclass

from .manuscript import Page, dimension, identifier

ALLOWED_CAPACITIES = (4, 8, 12, 16)


@dataclass(frozen=True)
class KeepRange:
    """Inclusive span of logical page IDs that must stay inside one signature."""

    first_id: str
    last_id: str

    @classmethod
    def read(cls, record):
        if not isinstance(record, dict):
            raise ValueError("Keep-together ranges need first_page and last_page IDs")
        return cls(
            identifier(record["first_page"], "keep-together first page"),
            identifier(record["last_page"], "keep-together last page"),
        )

    def record(self):
        return {"first_page": self.first_id, "last_page": self.last_id}


@dataclass(frozen=True)
class Conflict:
    """A continuous page span that no available signature length can contain."""

    first_page: int
    last_page: int
    first_id: str
    last_id: str
    length: int
    limit: int


class PlanningConflict(ValueError):
    """Raised when the keep-together spans cannot fit the available signature lengths."""

    def __init__(self, conflicts):
        self.conflicts = tuple(conflicts)
        details = "; ".join(
            (
                f"pages {item.first_page}-{item.last_page} ({item.first_id}..{item.last_id}), "
                f"{item.length} pages, but the longest signature holds {item.limit}"
                if item.length > item.limit
                else f"pages {item.first_page}-{item.last_page} ({item.first_id}..{item.last_id}), "
                f"{item.length} pages, cannot align a signature boundary with the allowed lengths"
            )
            for item in self.conflicts
        )
        super().__init__("Unbreakable page spans cannot be imposed: " + details)


@dataclass(frozen=True)
class Stock:
    name: str
    width: int
    height: int
    margin: int
    turn: str

    @classmethod
    def read(cls, record):
        stock = cls(
            identifier(record["name"], "stock name"),
            dimension(record["width"], "Stock width"),
            dimension(record["height"], "Stock height"),
            dimension(record["margin"], "Stock edge allowance"),
            record["turn"],
        )
        if stock.turn not in ("long", "short"):
            raise ValueError("Sheet turnover must be long or short")
        if 2 * stock.margin >= min(stock.width, stock.height):
            raise ValueError("Allowance leaves no printable area")
        return stock


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: int
    height: int


@dataclass(frozen=True)
class Slot:
    binding: int
    number: int
    page: Page | None


@dataclass(frozen=True)
class Placement:
    panel: str
    slot: Slot
    trim: Rect | None
    rotation: int


@dataclass(frozen=True)
class Sheet:
    number: int
    front: tuple[Placement, ...]
    back: tuple[Placement, ...]


@dataclass(frozen=True)
class Signature:
    number: int
    first: int
    capacity: int
    stock: Stock
    slots: tuple[Slot, ...]
    sheets: tuple[Sheet, ...]

    def snapshot(self):
        return {
            "number": self.number, "first": self.first, "capacity": self.capacity,
            "stock": asdict(self.stock),
            "pages": [slot.page.record() for slot in self.slots if slot.page is not None],
            "sheets": [
                {"number": sheet.number, "front": [placement_record(p) for p in sheet.front],
                 "back": [placement_record(p) for p in sheet.back]}
                for sheet in self.sheets
            ],
        }


def placement_record(placement):
    slot = placement.slot
    return {
        "panel": placement.panel, "binding": slot.binding,
        "logical_page": slot.number if slot.page is not None else None,
        "page_id": slot.page.id if slot.page is not None else None,
        "revision": slot.page.revision if slot.page is not None else None,
        "trim": asdict(placement.trim) if placement.trim is not None else None,
        "rotation": placement.rotation,
    }


def validate_capacity(capacity):
    if type(capacity) is not int or capacity not in ALLOWED_CAPACITIES:
        raise ValueError("Signature capacity must be 4, 8, 12 or 16")
    return capacity


def normalize_capacities(capacities):
    if isinstance(capacities, int):
        capacities = (capacities,)
    normalized = tuple(sorted({validate_capacity(value) for value in capacities}))
    if not normalized:
        raise ValueError("At least one signature length is required")
    return normalized


def resolve_ranges(pages, keep_together):
    """Resolve keep-together ID spans to 1-based inclusive intervals in reading order."""

    positions = {page.id: index + 1 for index, page in enumerate(pages)}
    intervals = []
    for keep in keep_together:
        if keep.first_id not in positions or keep.last_id not in positions:
            raise ValueError("Keep-together range names an unknown logical page")
        first, last = positions[keep.first_id], positions[keep.last_id]
        if first > last:
            raise ValueError("Keep-together range must follow the reading order")
        intervals.append((first, last))
    return tuple(sorted(intervals))


def merged_blocks(intervals):
    """Union overlapping or touching spans into the continuous blocks a cut would break."""

    blocks = []
    for first, last in intervals:
        if blocks and first <= blocks[-1][1] + 1:
            blocks[-1] = (blocks[-1][0], max(blocks[-1][1], last))
        else:
            blocks.append((first, last))
    return tuple(blocks)


def plan(pages, stock, capacities, keep_together=(), previous=()):
    """Partition the manuscript into mixed-length signatures by dynamic programming.

    Reading order, each signature's starting page and its capacity hold at the same
    time, and no keep-together span crosses a cut. Ties prefer the previous layout so
    unchanged signatures keep identical slots and their signed proofs, then minimize
    padding and sheet count and prefer longer signatures.
    """

    capacities = normalize_capacities(capacities)
    intervals = resolve_ranges(pages, keep_together)
    # Only a signature boundary landing strictly inside a span breaks it; a span
    # fully contained in one signature never creates a boundary at those pages.
    blocked_edges = set()
    for first, last in intervals:
        blocked_edges.update(range(first, last))

    total = len(pages)
    # state[position] = (cost, chosen capacity, previous position) for the best prefix.
    state = {0: ((0, 0, 0, ()), None, None)}
    for position in range(total):
        if position not in state:
            continue
        cost, _, _ = state[position]
        for capacity in capacities:
            used = min(capacity, total - position)
            end = position + used
            if end < total and end in blocked_edges:
                continue
            index = len(cost[3])
            matched = bool(
                index < len(previous)
                and previous[index].first == position + 1
                and previous[index].capacity == capacity
            )
            candidate = (
                cost[0] - matched,
                cost[1] + capacity - used,
                cost[2] + 1,
                cost[3] + (-capacity,),
            )
            if end not in state or candidate < state[end][0]:
                state[end] = (candidate, capacity, position)

    if total not in state:
        limit = max(capacities)
        conflicts = [
            Conflict(first, last, pages[first - 1].id, pages[last - 1].id, last - first + 1, limit)
            for first, last in merged_blocks(intervals)
            if last - first + 1 > limit
        ]
        if not conflicts:
            conflicts = [
                Conflict(first, last, pages[first - 1].id, pages[last - 1].id,
                        last - first + 1, limit)
                for first, last in merged_blocks(intervals)
            ]
        raise PlanningConflict(conflicts)

    chosen = []
    position = total
    while position > 0:
        _, capacity, previous_position = state[position]
        chosen.append(capacity)
        position = previous_position
    chosen.reverse()

    signatures, start = [], 0
    for index, capacity in enumerate(chosen):
        signatures.append(
            impose_signature(index + 1, start + 1, pages[start:start + capacity], stock, capacity)
        )
        start += capacity
    return tuple(signatures)


def impose_signature(number, first, pages, stock, capacity):
    slots = tuple(
        Slot(index + 1, first + index, pages[index] if index < len(pages) else None)
        for index in range(capacity)
    )
    sheets = []
    for layer in range(capacity // 4):
        low, high = 2 * layer, capacity - 1 - 2 * layer
        front = build_side((slots[high], slots[low]), stock, rotation=0)
        back_slots = (slots[low + 1], slots[high - 1])
        rotation = 0
        if stock.turn == "short":
            back_slots = back_slots[::-1]
            rotation = 180
        sheets.append(Sheet(layer + 1, front, build_side(back_slots, stock, rotation)))
    return Signature(number, first, capacity, stock, slots, tuple(sheets))


def build_side(slots, stock, rotation):
    return tuple(
        Placement(panel, slot, trim_rect(panel, slot.page, stock), rotation)
        for panel, slot in zip(("left", "right"), slots)
    )


def trim_rect(panel, page, stock):
    if page is None:
        return None
    fold = stock.width / 2
    if panel == "left":
        center = (stock.margin + fold) / 2
    else:
        center = (fold + stock.width - stock.margin) / 2
    return Rect(center - page.width / 2, (stock.height - page.height) / 2, page.width, page.height)


def trim_fits(placement, stock):
    rect = placement.trim
    if rect is None:
        return True
    fold = stock.width / 2
    left, right = (stock.margin, fold) if placement.panel == "left" else (fold, stock.width - stock.margin)
    return (
        left <= rect.x and rect.x + rect.width <= right
        and stock.margin <= rect.y and rect.y + rect.height <= stock.height - stock.margin
    )
