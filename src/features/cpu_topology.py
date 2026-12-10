"""
features/cpu_topology.py
What kind of cores this PC has, for core placement (after RoALT 1.7's placement, MIT).

Windows reports each logical processor as a CPU set with an efficiency class (higher = faster
core on Intel hybrid chips) and the last-level cache it shares. Ryzen chips with two dies
(CCDs) show two L3 caches; on an X3D chip the die with the bigger L3 is the gaming die.

`plan()` splits the CPU sets into a fast group (for the client you play and main accounts)
and a background group (for the other clients). On a PC whose cores are all the same there
is nothing to split and `plan()` says so. Placement uses CPU sets (SetProcessDefaultCpuSets),
which steer a client's threads without the hard limit of an affinity mask.
"""

from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes
from dataclasses import dataclass, field

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetSystemCpuSetInformation.argtypes = [
    ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.HANDLE, wintypes.ULONG,
]
_kernel32.GetSystemCpuSetInformation.restype = wintypes.BOOL
_kernel32.GetLogicalProcessorInformationEx.argtypes = [
    ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
]
_kernel32.GetLogicalProcessorInformationEx.restype = wintypes.BOOL

_RELATION_CACHE = 2
_CPU_SET_INFORMATION = 0


@dataclass(frozen=True)
class CpuSet:
    id: int
    group: int
    logical: int        # logical processor number within its group
    core: int
    cache: int          # last-level cache index
    efficiency: int
    parked: bool = False


@dataclass
class Plan:
    kind: str                       # "hybrid", "dies" or "uniform"
    fast: list[int] = field(default_factory=list)        # CPU set IDs
    background: list[int] = field(default_factory=list)
    summary: str = ""

    @property
    def useful(self) -> bool:
        return self.kind != "uniform" and bool(self.fast) and bool(self.background)


def cpu_sets() -> list[CpuSet]:
    """Every CPU set Windows reports for this PC (empty if the call isn't available)."""
    needed = wintypes.ULONG(0)
    _kernel32.GetSystemCpuSetInformation(None, 0, ctypes.byref(needed), None, 0)
    if not needed.value:
        return []
    buffer = ctypes.create_string_buffer(needed.value)
    if not _kernel32.GetSystemCpuSetInformation(buffer, needed, ctypes.byref(needed), None, 0):
        return []
    raw = buffer.raw[:needed.value]
    sets: list[CpuSet] = []
    offset = 0
    while offset + 8 <= len(raw):
        size, kind = struct.unpack_from("<II", raw, offset)
        if size <= 0:
            break
        if kind == _CPU_SET_INFORMATION and offset + 20 <= len(raw):
            set_id, group, logical, core, cache, _numa, efficiency, flags = struct.unpack_from(
                "<IHBBBBBB", raw, offset + 8,
            )
            sets.append(CpuSet(set_id, group, logical, core, cache, efficiency, bool(flags & 0x1)))
        offset += size
    return sets


def l3_sizes() -> dict[tuple[int, int], int]:
    """{(group, logical processor): size in bytes of the L3 cache it uses}."""
    needed = wintypes.DWORD(0)
    _kernel32.GetLogicalProcessorInformationEx(_RELATION_CACHE, None, ctypes.byref(needed))
    if not needed.value:
        return {}
    buffer = ctypes.create_string_buffer(needed.value)
    if not _kernel32.GetLogicalProcessorInformationEx(_RELATION_CACHE, buffer, ctypes.byref(needed)):
        return {}
    raw = buffer.raw[:needed.value]
    sizes: dict[tuple[int, int], int] = {}
    offset = 0
    while offset + 8 <= len(raw):
        relationship, size = struct.unpack_from("<II", raw, offset)
        if size <= 0:
            break
        if relationship == _RELATION_CACHE:
            # CACHE_RELATIONSHIP: Level, Associativity (BYTE), LineSize (WORD), CacheSize (DWORD),
            # Type (DWORD), Reserved[18], GroupCount (WORD), then GROUP_AFFINITY entries.
            level = raw[offset + 8]
            cache_size = struct.unpack_from("<I", raw, offset + 12)[0]
            group_count = struct.unpack_from("<H", raw, offset + 38)[0] or 1
            if level == 3:
                for index in range(group_count):
                    entry = offset + 40 + index * 16
                    if entry + 10 > offset + size:
                        break
                    mask, group = struct.unpack_from("<QH", raw, entry)
                    for bit in range(64):
                        if mask >> bit & 1:
                            sizes[(group, bit)] = cache_size
        offset += size
    return sizes


def _ids(sets) -> list[int]:
    return sorted(s.id for s in sets)


def plan(sets: list[CpuSet] | None = None, caches: dict | None = None) -> Plan:
    """Which CPU sets the played client gets and which the background clients get."""
    sets = [s for s in (cpu_sets() if sets is None else sets)]
    if len(sets) < 2:
        return Plan("uniform", summary="Not enough cores to split.")
    classes = sorted({s.efficiency for s in sets})
    if len(classes) > 1:
        fast = [s for s in sets if s.efficiency == classes[-1]]
        slow = [s for s in sets if s.efficiency != classes[-1]]
        fast_cores = len({(s.group, s.core) for s in fast})
        slow_cores = len({(s.group, s.core) for s in slow})
        return Plan(
            "hybrid", _ids(fast), _ids(slow),
            f"{fast_cores} performance cores for the client you play, "
            f"{slow_cores} efficiency cores for background clients.",
        )
    dies = sorted({s.cache for s in sets})
    if len(dies) > 1:
        caches = l3_sizes() if caches is None else caches
        die_l3: dict[int, int] = {}
        for s in sets:
            die_l3[s.cache] = max(die_l3.get(s.cache, 0), caches.get((s.group, s.logical), 0))
        # The die with the biggest L3 (X3D) plays; on equal dies the first one does.
        game_die = max(dies, key=lambda d: (die_l3.get(d, 0), -d))
        fast = [s for s in sets if s.cache == game_die]
        slow = [s for s in sets if s.cache != game_die]
        bigger = die_l3.get(game_die, 0) > min(die_l3.values() or [0])
        return Plan(
            "dies", _ids(fast), _ids(slow),
            f"{len(dies)} CPU dies: die {dies.index(game_die) + 1}"
            + (" (the one with extra cache)" if bigger else "")
            + " for the client you play, the others for background clients.",
        )
    return Plan("uniform", summary="All cores are the same kind, so placement has nothing to split.")


_cached: Plan | None = None


def cached_plan() -> Plan:
    global _cached
    if _cached is None:
        try:
            _cached = plan()
        except Exception as exc:
            _cached = Plan("uniform", summary=f"Could not read the CPU layout: {exc}")
    return _cached
