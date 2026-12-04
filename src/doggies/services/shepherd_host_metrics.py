"""会議後の文字起こしの観測に使う、PC の状態の読み取り（#2954）。

文字起こしが PC をどれだけ使ったか・PC 全体がどれだけ混んでいたか・途中でスリープしたかを、
依存を足さずに（標準ライブラリと OS の API だけで）読む。値が読めなかったときは ``None`` と
理由を返し、0 や ``unknown`` に丸めない（憲章 5）。挙動は何も変えない。

Windows は ctypes で Win32 API を直接呼ぶ。macOS / Linux は ``resource`` / ``sysctl`` /
``/proc`` を使う。どれも読むだけで、プロセスや設定を変えない。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from doggies.models.transcription import RECOGNIZERS

_WINDOWS = sys.platform == "win32"


@lru_cache(maxsize=1)
def _kernel32() -> Any:
    """kernel32（repo の他の Win32 呼び出しと同じく ``use_last_error=True``）。Windows 以外では呼ばない。"""
    import ctypes

    return ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]


#: 同じ PC で走っている文字起こしとして数える実行ファイル名（拡張子なし・小文字）。
#: 文字起こしの手段の表の実行基盤の名前から引く（手段を足せば数える対象にも入る。#3169）。
TRANSCRIBER_NAMES = frozenset(rec.runtime for rec in RECOGNIZERS)


# ---------------------------------------------------------------------------
# 時計
# ---------------------------------------------------------------------------


def awake_clock() -> tuple[float, str]:
    """スリープ中は進まない時計の現在値（秒）と、その時計の名前。

    壁時計との差で、区間の途中でスリープしていた時間が分かる。Windows の ``time.monotonic()`` は
    スリープ中も進みうるので、スリープを除く ``QueryUnbiasedInterruptTime`` を使う。macOS の
    ``time.monotonic()``（``mach_absolute_time``）と Linux の ``CLOCK_MONOTONIC`` はスリープ中に進まない。
    """
    if _WINDOWS:
        value = _windows_unbiased_interrupt_time()
        if value is not None:
            return value, "QueryUnbiasedInterruptTime"
        return time.monotonic(), "monotonic_fallback"
    return time.monotonic(), "monotonic"


def _windows_unbiased_interrupt_time() -> float | None:
    import ctypes

    ticks = ctypes.c_ulonglong()
    try:
        ok = _kernel32().QueryUnbiasedInterruptTime(ctypes.byref(ticks))
    except (AttributeError, OSError):
        return None
    return ticks.value / 10_000_000 if ok else None


# ---------------------------------------------------------------------------
# コア数
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def cpu_counts() -> dict[str, Any]:
    """論理プロセッサ数・物理コア数と、物理コア数の出どころ（読めなければ ``None`` と理由）。"""
    logical = os.cpu_count()
    physical, source = _physical_cores()
    return {"logical_processors": logical, "physical_cores": physical, "physical_cores_source": source}


def _physical_cores() -> tuple[int | None, str]:
    try:
        if _WINDOWS:
            count = _windows_physical_cores()
            return (count, "GetLogicalProcessorInformationEx") if count else (None, "unavailable")
        if sys.platform == "darwin":
            out = subprocess.run(
                ["sysctl", "-n", "hw.physicalcpu"], capture_output=True, text=True, timeout=5, check=True
            ).stdout
            return int(out.strip()), "sysctl"
        cores = set()
        physical_id = core_id = None
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                key, _, value = line.partition(":")
                key = key.strip()
                if key == "physical id":
                    physical_id = value.strip()
                elif key == "core id":
                    core_id = value.strip()
                elif not line.strip():
                    if core_id is not None:
                        cores.add((physical_id, core_id))
                    physical_id = core_id = None
        if core_id is not None:
            cores.add((physical_id, core_id))
        return (len(cores), "/proc/cpuinfo") if cores else (None, "unavailable")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, f"unavailable:{type(exc).__name__}"


def _windows_physical_cores() -> int | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    relation_processor_core = 0
    length = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(relation_processor_core, None, ctypes.byref(length))
    if not length.value:
        return None
    buffer = ctypes.create_string_buffer(length.value)
    if not kernel32.GetLogicalProcessorInformationEx(relation_processor_core, buffer, ctypes.byref(length)):
        return None
    count = offset = 0
    while offset < length.value:
        # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX は DWORD Relationship, DWORD Size で始まる可変長の列。
        size = int.from_bytes(buffer.raw[offset + 4 : offset + 8], "little")
        if size <= 0:
            break
        count += 1
        offset += size
    return count or None


# ---------------------------------------------------------------------------
# PC 全体の CPU とメモリ
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SystemSnapshot:
    """PC 全体の CPU とメモリの、ある時点の値。CPU 使用率は 2 時点の差から出す。"""

    #: Windows の PC 全体の CPU の累積 ``(busy, total)``。POSIX と読めなかったときは ``None``。
    cpu_ticks: tuple[int, int] | None
    load_avg_1m: float | None
    memory_available_mb: int | None
    memory_total_mb: int | None
    unavailable: tuple[str, ...]


def system_snapshot() -> SystemSnapshot:
    """PC 全体の CPU の累積時間（Windows）または負荷平均（POSIX）と、空きメモリ。"""
    unavailable: list[str] = []
    ticks = None
    load = None
    if _WINDOWS:
        ticks = _windows_system_times()
        if ticks is None:
            unavailable.append("system_cpu")
    else:
        try:
            load = round(os.getloadavg()[0], 2)
        except (AttributeError, OSError):
            unavailable.append("load_avg")
    available, memory_total = _memory()
    if available is None:
        unavailable.append("memory")
    return SystemSnapshot(ticks, load, available, memory_total, tuple(unavailable))


def system_cpu_percent(before: SystemSnapshot, after: SystemSnapshot) -> float | None:
    """2 時点の間の PC 全体の CPU 使用率（%）。Windows 以外・読めなかったときは ``None``。"""
    if before.cpu_ticks is None or after.cpu_ticks is None:
        return None
    total = after.cpu_ticks[1] - before.cpu_ticks[1]
    if total <= 0:
        return None
    return round(100 * (after.cpu_ticks[0] - before.cpu_ticks[0]) / total, 1)


def _windows_system_times() -> tuple[int, int] | None:
    import ctypes
    from ctypes import wintypes

    idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    try:
        ok = _kernel32().GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    except (AttributeError, OSError):
        return None
    if not ok:
        return None
    # kernel には idle が含まれる。
    total = _filetime(kernel) + _filetime(user)
    return total - _filetime(idle), total


def _filetime(value: Any) -> int:
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


def _memory() -> tuple[int | None, int | None]:
    try:
        if _WINDOWS:
            return _windows_memory()
        if sys.platform.startswith("linux"):
            values: dict[str, int] = {}
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    key, _, rest = line.partition(":")
                    if key in ("MemAvailable", "MemTotal"):
                        values[key] = int(rest.split()[0]) // 1024
            return values.get("MemAvailable"), values.get("MemTotal")
    except (OSError, ValueError):
        return None, None
    # macOS は空きメモリを 1 つの値で返す安価な API が無いので読まない（vm_stat の解釈は分かれる）。
    return None, None


def _windows_memory() -> tuple[int | None, int | None]:
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not _kernel32().GlobalMemoryStatusEx(ctypes.byref(status)):
        return None, None
    return status.ullAvailPhys // (1024 * 1024), status.ullTotalPhys // (1024 * 1024)


# ---------------------------------------------------------------------------
# 子プロセス（文字起こし）の CPU 時間と最大メモリ
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChildUsage:
    """子プロセスの CPU 時間（秒）と最大メモリ（MB）。``source`` はどう読んだか、読めなければ理由。"""

    cpu_s: float | None
    peak_memory_mb: float | None
    source: str


def children_cpu_snapshot() -> tuple[float, float] | None:
    """POSIX: 終了済みの子プロセスの CPU 時間の累計（秒）と最大常駐メモリ（MB）。Windows は ``None``。

    区間の前後の差が、その区間に終わった子（文字起こし）の CPU 時間になる。最大メモリは
    これまでに終わった子の中の最大で、区間ごとの値ではない。
    """
    if _WINDOWS:
        return None
    import resource

    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    # ru_maxrss は macOS ではバイト、Linux では KB。
    rss_mb = usage.ru_maxrss / (1024 * 1024) if sys.platform == "darwin" else usage.ru_maxrss / 1024
    return usage.ru_utime + usage.ru_stime, rss_mb


# ---------------------------------------------------------------------------
# 同じ PC で走っている文字起こし
# ---------------------------------------------------------------------------


def running_transcribers() -> tuple[int | None, str]:
    """同じ PC で今走っている文字起こしの実行ファイル（``TRANSCRIBER_NAMES``）の数と、数え方。

    ほかの会議・ほかの project の文字起こしも数える（CPU を取り合う相手だから）。
    """
    try:
        names = _windows_process_names() if _WINDOWS else _posix_process_names()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, f"unavailable:{type(exc).__name__}"
    if names is None:
        return None, "unavailable"
    count = sum(1 for name in names if _stem(name) in TRANSCRIBER_NAMES)
    return count, "CreateToolhelp32Snapshot" if _WINDOWS else "ps"


def _stem(name: str) -> str:
    base = re.split(r"[\\/]", name.strip())[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _posix_process_names() -> list[str]:
    out = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True, timeout=5, check=True).stdout
    return out.splitlines()


def _windows_process_names() -> list[str] | None:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = _kernel32()
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return None
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        names: list[str] = []
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            names.append(entry.szExeFile)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return names
    finally:
        kernel32.CloseHandle(snapshot)
