import random
import textwrap
from dataclasses import dataclass

@dataclass
class Case:
    group: str       # "target": fails before the fix. "regression": must keep passing.
    code: str        # runs inside the sandbox and must set a variable called `result`
    expect: object   # compared in the harness only; never sent to the sandbox

@dataclass
class TaskInstance:
    task_id: str
    title: str
    difficulty: str
    instructions: str
    files: dict      # starting files the agent can see
    cases: list      # hidden checks (list of Case)
    reference: dict  # files that solve the task; used by the oracle baseline

def _case(group, code, expect):
    return Case(group, textwrap.dedent(code).strip(), expect)

# ---------------------------------------------------------------- warehouse_allocation
def warehouse_allocation_task(seed):
    return TaskInstance(
        task_id="warehouse_allocation",
        title="Fix SKU Zone Allocation",
        difficulty="easy",
        instructions=(
            "`logistics.assign_zone` should route items to the correct storage zone based on "
            "their storage type ('ambient', 'cold', 'hazmat') and weight constraints. "
            "Items over 50kg must go to 'heavy-bay' regardless of type. Fix the routing logic."
        ),
        files={
            "logistics.py": textwrap.dedent('''\
                def assign_zone(sku_type, weight):
                    """Determine storage zone for a warehouse item."""
                    if weight > 50:
                        return "standard-rack"
                    if sku_type == "cold":
                        return "cold-storage"
                    elif sku_type == "hazmat":
                        return "hazmat-vault"
                    return "ambient-zone"
            ''')
        },
        cases=[
            _case("target", 'from logistics import assign_zone\nresult = assign_zone("cold", 60)', "heavy-bay"),
            _case("target", 'from logistics import assign_zone\nresult = assign_zone("ambient", 55)', "heavy-bay"),
            _case("regression", 'from logistics import assign_zone\nresult = assign_zone("cold", 15)', "cold-storage"),
            _case("regression", 'from logistics import assign_zone\nresult = assign_zone("hazmat", 10)', "hazmat-vault"),
            _case("regression", 'from logistics import assign_zone\nresult = assign_zone("ambient", 20)', "ambient-zone"),
        ],
        reference={
            "logistics.py": textwrap.dedent('''\
                def assign_zone(sku_type, weight):
                    if weight > 50:
                        return "heavy-bay"
                    if sku_type == "cold":
                        return "cold-storage"
                    elif sku_type == "hazmat":
                        return "hazmat-vault"
                    return "ambient-zone"
            ''')
        }
    )

# ---------------------------------------------------------------- dock_scheduler
def dock_scheduler_task(seed):
    return TaskInstance(
        task_id="dock_scheduler",
        title="Resolve Dock Loading Overlaps",
        difficulty="medium",
        instructions=(
            "`logistics.schedule_docks` should take a list of truck departure time intervals [start, end] "
            "and merge overlapping dock schedules, returning them sorted by start time. "
            "Intervals that touch (e.g., [8, 10] and [10, 12]) count as overlapping."
        ),
        files={
            "logistics.py": textwrap.dedent('''\
                def schedule_docks(intervals):
                    """Merge overlapping truck dock schedules."""
                    merged = []
                    for start, end in intervals:
                        if merged and start < merged[-1][1]:
                            merged[-1][1] = max(merged[-1][1], end)
                        else:
                            merged.append([start, end])
                    return merged
            ''')
        },
        cases=[
            _case("target", 'from logistics import schedule_docks\nresult = schedule_docks([[8, 10], [10, 12], [15, 18]])', [[8, 12], [15, 18]]),
            _case("target", 'from logistics import schedule_docks\nresult = schedule_docks([[5, 9], [1, 5], [7, 8]])', [[1, 9]]),
            _case("regression", 'from logistics import schedule_docks\nresult = schedule_docks([[1, 3], [5, 6]])', [[1, 3], [5, 6]]),
            _case("regression", 'from logistics import schedule_docks\nresult = schedule_docks([])', []),
        ],
        reference={
            "logistics.py": textwrap.dedent('''\
                def schedule_docks(intervals):
                    merged = []
                    for start, end in sorted(intervals):
                        if merged and start <= merged[-1][1]:
                            merged[-1][1] = max(merged[-1][1], end)
                        else:
                            merged.append([start, end])
                    return merged
            ''')
        }
    )

# ---------------------------------------------------------------- inventory_lru_cache
def inventory_cache_task(seed):
    head = "from logistics import SKUTracker\n"
    return TaskInstance(
        task_id="inventory_lru_cache",
        title="Warehouse High-Speed SKU Cache",
        difficulty="medium",
        instructions=(
            "`logistics.SKUTracker` manages a fixed-capacity cache of recently scanned SKUs. "
            "When full, it must evict the least recently used SKU. Both `get` and `put` must mark "
            "a SKU as most recently used. Return -1 for missing SKUs."
        ),
        files={
            "logistics.py": textwrap.dedent('''\
                class SKUTracker:
                    def __init__(self, capacity):
                        self.capacity = capacity
                        self.data = {}
                    def get(self, key):
                        return self.data.get(key, -1)
                    def put(self, key, value):
                        if len(self.data) >= self.capacity and key not in self.data:
                            del self.data[next(iter(self.data))]
                        self.data[key] = value
            ''')
        },
        cases=[
            _case("target", head + "c = SKUTracker(2)\nc.put('SKU-1', 100); c.put('SKU-2', 200); c.get('SKU-1'); c.put('SKU-3', 300)\nresult = [c.get('SKU-1'), c.get('SKU-2'), c.get('SKU-3')]", [100, -1, 300]),
            _case("regression", head + "c = SKUTracker(1)\nresult = c.get('MISSING')", -1),
        ],
        reference={
            "logistics.py": textwrap.dedent('''\
                class SKUTracker:
                    def __init__(self, capacity):
                        self.capacity = capacity
                        self.data = {}
                    def get(self, key):
                        if key not in self.data:
                            return -1
                        val = self.data.pop(key)
                        self.data[key] = val
                        return val
                    def put(self, key, value):
                        if key in self.data:
                            self.data.pop(key)
                        elif len(self.data) >= self.capacity:
                            self.data.pop(next(iter(self.data)))
                        self.data[key] = value
            ''')
        }
    )

# ---------------------------------------------------------------- bulk_order_discount (Seeded)
def bulk_discount_task(seed):
    rng = random.Random(seed)
    unit = rng.choice([10.0, 15.5, 25.0])
    t1 = rng.randint(10, 20)
    t2 = t1 + rng.randint(10, 15)
    d1 = rng.choice([5, 10])
    d2 = d1 + rng.choice([5, 10])
    header = f"UNIT_PRICE = {unit}\nTIERS = [({t2}, {d2}), ({t1}, {d1})]\n\n"
    body = textwrap.dedent('''\
        def calculate_bulk_total(qty):
            total = qty * UNIT_PRICE
            for min_qty, pct in TIERS:
                if qty {cmp} min_qty:
                    total = total * (100 - pct) / 100
                    break
            return {ret}
    ''')
    buggy = header + body.format(cmp=">", ret="int(total * 100) / 100")
    fixed = header + body.format(cmp=">=", ret="round(total, 2)")

    def total(src, q):
        ns = {}
        exec(src, ns)
        return ns["calculate_bulk_total"](q)

    def case(group, q):
        return _case(group, f"from logistics import calculate_bulk_total\nresult = calculate_bulk_total({q})", total(fixed, q))

    cases = [case("target", t1), case("target", t2), case("regression", 1)]
    return TaskInstance(
        task_id="bulk_discount",
        title="Warehouse Bulk Order Pricing",
        difficulty="hard",
        instructions=(
            "`logistics.calculate_bulk_total` should apply bulk tier discounts when order quantity "
            "reaches the minimum threshold (inclusive), rounding to 2 decimal places."
        ),
        files={"logistics.py": buggy},
        cases=cases,
        reference={"logistics.py": fixed}
    )

# ---------------------------------------------------------------- route_optimizer
def route_optimizer_task(seed):
    return TaskInstance(
        task_id="route_optimizer",
        title="Parse Combined Delivery Durations",
        difficulty="easy",
        instructions=(
            "`logistics.parse_transit_time` should accept combined transit strings like '2h30m' or '45m10s' "
            "and return total seconds as an int. Invalid inputs must raise ValueError."
        ),
        files={
            "logistics.py": textwrap.dedent('''\
                UNITS = {"s": 1, "m": 60, "h": 3600}
                def parse_transit_time(text):
                    return int(text[:-1]) * UNITS[text[-1]]
            ''')
        },
        cases=[
            _case("target", 'from logistics import parse_transit_time\nresult = parse_transit_time("1h30m")', 5400),
            _case("target", 'from logistics import parse_transit_time\nresult = parse_transit_time("45m10s")', 2710),
            _case("regression", 'from logistics import parse_transit_time\nresult = parse_transit_time("45s")', 45),
            _case("regression", 'from logistics import parse_transit_time\nresult = parse_transit_time("2h")', 7200),
            _case("regression", 'from logistics import parse_transit_time\ntry:\n    parse_transit_time("1x")\n    result = "no-error"\nexcept ValueError:\n    result = "ValueError"', "ValueError"),
        ],
        reference={
            "logistics.py": textwrap.dedent('''\
                import re
                UNITS = {"s": 1, "m": 60, "h": 3600}
                _PART = re.compile(r"(\\d+)([smh])")
                def parse_transit_time(text):
                    if not text or not re.fullmatch(r"(?:\\d+[smh])+", text):
                        raise ValueError(f"invalid duration: {text!r}")
                    return sum(int(n) * UNITS[u] for n, u in _PART.findall(text))
            ''')
        }
    )


# ---------------------------------------------------------------- manifest_reconciliation
def manifest_reconciliation_task(seed):
    return TaskInstance(
        task_id="manifest_reconciliation",
        title="Reconcile Scanned Shipment Manifests",
        difficulty="medium",
        instructions=(
            "`logistics.reconcile_manifest(expected, scanned)` must compare two shipment lists and "
            "return a dict with sorted `missing`, `unexpected`, and `duplicates` lists. A duplicate "
            "is every SKU scanned more than once; preserve each SKU only once in that output."
        ),
        files={
            "logistics.py": textwrap.dedent('''\
                def reconcile_manifest(expected, scanned):
                    expected_set = set(expected)
                    scanned_set = set(scanned)
                    return {
                        "missing": sorted(expected_set - scanned_set),
                        "unexpected": sorted(scanned_set - expected_set),
                        "duplicates": [],
                    }
            ''')
        },
        cases=[
            _case("target", "from logistics import reconcile_manifest\nresult = reconcile_manifest(['A', 'B', 'C'], ['A', 'A', 'C', 'X'])", {
                "missing": ["B"], "unexpected": ["X"], "duplicates": ["A"]}),
            _case("target", "from logistics import reconcile_manifest\nresult = reconcile_manifest(['SKU-2', 'SKU-1'], ['SKU-3', 'SKU-2', 'SKU-3'])", {
                "missing": ["SKU-1"], "unexpected": ["SKU-3"], "duplicates": ["SKU-3"]}),
            _case("regression", "from logistics import reconcile_manifest\nresult = reconcile_manifest([], [])", {
                "missing": [], "unexpected": [], "duplicates": []}),
            _case("regression", "from logistics import reconcile_manifest\nresult = reconcile_manifest(['A'], ['A'])", {
                "missing": [], "unexpected": [], "duplicates": []}),
        ],
        reference={
            "logistics.py": textwrap.dedent('''\
                from collections import Counter

                def reconcile_manifest(expected, scanned):
                    expected_set = set(expected)
                    scanned_set = set(scanned)
                    counts = Counter(scanned)
                    return {
                        "missing": sorted(expected_set - scanned_set),
                        "unexpected": sorted(scanned_set - expected_set),
                        "duplicates": sorted(item for item, count in counts.items() if count > 1),
                    }
            ''')
        }
    )


# ---------------------------------------------------------------- restock_planner (Seeded)
def restock_planner_task(seed):
    rng = random.Random(seed)
    lead_days = rng.randint(2, 5)
    safety_days = rng.randint(1, 3)
    case_pack = rng.choice([6, 12, 24])
    demand = rng.randint(8, 20)
    needed = demand * (lead_days + safety_days)

    def expected(stock):
        shortfall = max(0, needed - stock)
        return ((shortfall + case_pack - 1) // case_pack) * case_pack

    header = (
        f"LEAD_DAYS = {lead_days}\nSAFETY_DAYS = {safety_days}\n"
        f"CASE_PACK = {case_pack}\nDAILY_DEMAND = {demand}\n\n"
    )
    body = textwrap.dedent('''\
        def reorder_quantity(stock):
            target = DAILY_DEMAND * ({days})
            shortfall = max(0, target - stock)
            return {formula}
    ''')
    buggy = header + body.format(days="LEAD_DAYS + SAFETY_DAYS", formula="(shortfall // CASE_PACK) * CASE_PACK")
    fixed = header + body.format(days="LEAD_DAYS + SAFETY_DAYS", formula="((shortfall + CASE_PACK - 1) // CASE_PACK) * CASE_PACK")
    cases = [
        _case("target", f"from logistics import reorder_quantity\nresult = reorder_quantity({needed - 1})", expected(needed - 1)),
        _case("target", f"from logistics import reorder_quantity\nresult = reorder_quantity({max(0, needed - case_pack + 1)})", expected(max(0, needed - case_pack + 1))),
        _case("regression", f"from logistics import reorder_quantity\nresult = reorder_quantity({needed + case_pack})", 0),
        _case("regression", "from logistics import reorder_quantity\nresult = reorder_quantity(0)", expected(0)),
        _case("regression", f"from logistics import reorder_quantity\nresult = reorder_quantity({needed})", 0),
    ]
    return TaskInstance(
        task_id="restock_planner",
        title="Plan Case-Packed Replenishment",
        difficulty="hard",
        instructions=(
            "`logistics.reorder_quantity(stock)` must cover demand during the lead time plus the safety "
            "window, order whole case packs, and return zero when stock already meets the target. "
            "The constants in the file are generated for this episode."
        ),
        files={"logistics.py": buggy},
        cases=cases,
        reference={"logistics.py": fixed},
    )


# ---------------------------------------------------------------- dispatch_window (multi-file, seeded)
def dispatch_window_task(seed):
    return TaskInstance(
        task_id="dispatch_window",
        title="Select Orders for the Dispatch Wave",
        difficulty="hard",
        instructions=(
            "Fix `dispatch.select_dispatches`. It should consider only orders whose `ready_at` is at or "
            "before `now` and which are not cancelled, then choose at most `capacity` order IDs. Sort by "
            "service priority from `rules.py` (express before standard), then earliest deadline, then ID."
        ),
        files={
            "rules.py": "SERVICE_WEIGHT = {'standard': 1, 'express': 2}\n",
            "dispatch.py": textwrap.dedent('''\
                from rules import SERVICE_WEIGHT

                def select_dispatches(orders, now, capacity):
                    eligible = [o for o in orders if o["ready_at"] <= now]
                    eligible.sort(key=lambda o: (o["deadline"], o["id"]))
                    return [o["id"] for o in eligible[:capacity]]
            ''')
        },
        cases=[
            _case("target", "from dispatch import select_dispatches\norders = [\n {'id':'B','service':'standard','ready_at':1,'deadline':2,'cancelled':False},\n {'id':'A','service':'express','ready_at':1,'deadline':8,'cancelled':False},\n {'id':'C','service':'express','ready_at':9,'deadline':1,'cancelled':False}\n]\nresult = select_dispatches(orders, 5, 2)", ["A", "B"]),
            _case("target", "from dispatch import select_dispatches\norders = [\n {'id':'Z','service':'standard','ready_at':1,'deadline':4,'cancelled':True},\n {'id':'Y','service':'express','ready_at':1,'deadline':4,'cancelled':False},\n {'id':'X','service':'express','ready_at':1,'deadline':4,'cancelled':False}\n]\nresult = select_dispatches(orders, 5, 3)", ["X", "Y"]),
            _case("regression", "from dispatch import select_dispatches\nresult = select_dispatches([], 10, 4)", []),
            _case("regression", "from dispatch import select_dispatches\nresult = select_dispatches([{'id':'A','service':'standard','ready_at':20,'deadline':1,'cancelled':False}], 10, 1)", []),
        ],
        reference={
            "rules.py": "SERVICE_WEIGHT = {'standard': 1, 'express': 2}\n",
            "dispatch.py": textwrap.dedent('''\
                from rules import SERVICE_WEIGHT

                def select_dispatches(orders, now, capacity):
                    eligible = [
                        o for o in orders
                        if o["ready_at"] <= now and not o.get("cancelled", False)
                    ]
                    eligible.sort(key=lambda o: (-SERVICE_WEIGHT[o["service"]], o["deadline"], o["id"]))
                    return [o["id"] for o in eligible[:max(0, capacity)]]
            ''')
        }
    )

TASKS = {
    "warehouse_allocation": warehouse_allocation_task,
    "dock_scheduler": dock_scheduler_task,
    "inventory_lru_cache": inventory_cache_task,
    "bulk_discount": bulk_discount_task,
    "route_optimizer": route_optimizer_task,
    "manifest_reconciliation": manifest_reconciliation_task,
    "restock_planner": restock_planner_task,
    "dispatch_window": dispatch_window_task,
}
DEMO_TASK = "warehouse_allocation"

def build_task(task_id, seed):
    if task_id not in TASKS:
        raise KeyError(f"unknown task '{task_id}'. Available: {', '.join(TASKS)}")
    return TASKS[task_id](seed)
