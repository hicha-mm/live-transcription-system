#!/usr/bin/env python3
"""Cross-platform hardware and runtime profiler for the local AI host.

The profiler is read-only. Run it on the host for full machine information;
when run in Docker, it also reports visible cgroup limits.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def read_text(path: str | Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def run_command(args: list[str], timeout: float = 4.0) -> str | None:
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        if completed.returncode == 0:
            return completed.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def parse_size_bytes(value: str | None) -> int | None:
    if value is None:
        return None
    value = value.strip()
    if not value or value == "max":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def linux_cpuinfo() -> dict[str, Any]:
    raw = read_text("/proc/cpuinfo") or ""
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in raw.splitlines() + [""]:
        if not line.strip():
            if current:
                records.append(current)
                current = {}
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            current[key.strip()] = value.strip()

    first = records[0] if records else {}
    model = (
        first.get("model name")
        or first.get("Hardware")
        or first.get("Processor")
        or platform.processor()
        or None
    )
    vendor = first.get("vendor_id") or first.get("CPU implementer")
    physical_pairs = {
        (item.get("physical id"), item.get("core id"))
        for item in records
        if item.get("physical id") is not None and item.get("core id") is not None
    }
    physical_cores = len(physical_pairs) or None
    return {
        "model": model,
        "vendor": vendor,
        "logical_cores": os.cpu_count(),
        "physical_cores": physical_cores,
        "architecture": platform.machine(),
    }


def cpu_info() -> dict[str, Any]:
    if sys.platform.startswith("linux"):
        info = linux_cpuinfo()
    else:
        info = {
            "model": platform.processor() or None,
            "vendor": None,
            "logical_cores": os.cpu_count(),
            "physical_cores": None,
            "architecture": platform.machine(),
        }

    if sys.platform == "darwin":
        info["model"] = run_command(["sysctl", "-n", "machdep.cpu.brand_string"]) or info["model"]
        physical = run_command(["sysctl", "-n", "hw.physicalcpu"])
        logical = run_command(["sysctl", "-n", "hw.logicalcpu"])
        if physical and physical.isdigit():
            info["physical_cores"] = int(physical)
        if logical and logical.isdigit():
            info["logical_cores"] = int(logical)
    elif sys.platform == "win32":
        ps = (
            "$c=Get-CimInstance Win32_Processor | Select-Object -First 1 "
            "Name,NumberOfCores,NumberOfLogicalProcessors; $c | ConvertTo-Json -Compress"
        )
        output = run_command(["powershell", "-NoProfile", "-Command", ps])
        if output:
            try:
                import json as _json
                data = _json.loads(output)
                info["model"] = data.get("Name") or info["model"]
                info["physical_cores"] = data.get("NumberOfCores") or info["physical_cores"]
                info["logical_cores"] = data.get("NumberOfLogicalProcessors") or info["logical_cores"]
            except (ValueError, AttributeError):
                pass
    return info


def linux_memory() -> dict[str, int | None]:
    meminfo = read_text("/proc/meminfo") or ""
    values: dict[str, int] = {}
    for line in meminfo.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields = value.strip().split()
        if fields and fields[0].isdigit():
            # Linux meminfo reports kB.
            values[key] = int(fields[0]) * 1024
    return {
        "total_bytes": values.get("MemTotal"),
        "available_bytes": values.get("MemAvailable"),
        "free_bytes": values.get("MemFree"),
    }


def memory_info() -> dict[str, int | None]:
    try:
        import psutil  # optional, used for cross-platform availability metrics
        vm = psutil.virtual_memory()
        return {
            "total_bytes": int(vm.total),
            "available_bytes": int(vm.available),
            "free_bytes": int(vm.free),
        }
    except ImportError:
        if sys.platform.startswith("linux"):
            return linux_memory()
        if sys.platform == "darwin":
            total = run_command(["sysctl", "-n", "hw.memsize"])
            return {
                "total_bytes": int(total) if total and total.isdigit() else None,
                "available_bytes": None,
                "free_bytes": None,
            }
        return {"total_bytes": None, "available_bytes": None, "free_bytes": None}


def count_cpu_list(value: str | None) -> int | None:
    if not value:
        return None
    total = 0
    try:
        for item in value.split(","):
            bounds = item.strip().split("-", 1)
            start = int(bounds[0])
            end = int(bounds[1]) if len(bounds) == 2 else start
            if end < start:
                return None
            total += end - start + 1
        return total or None
    except ValueError:
        return None


def cgroup_info() -> dict[str, Any]:
    result: dict[str, Any] = {
        "version": None,
        "memory_limit_bytes": None,
        "memory_current_bytes": None,
        "memory_available_bytes": None,
        "cpu_quota_cores": None,
        "cpuset": None,
        "cpuset_cores": None,
    }
    if not sys.platform.startswith("linux"):
        return result

    if Path("/sys/fs/cgroup/cgroup.controllers").exists():
        result["version"] = 2
        result["memory_limit_bytes"] = parse_size_bytes(read_text("/sys/fs/cgroup/memory.max"))
        result["memory_current_bytes"] = parse_size_bytes(read_text("/sys/fs/cgroup/memory.current"))
        if result["memory_limit_bytes"] is not None and result["memory_current_bytes"] is not None:
            result["memory_available_bytes"] = max(
                0, result["memory_limit_bytes"] - result["memory_current_bytes"]
            )
        cpu_max = read_text("/sys/fs/cgroup/cpu.max")
        if cpu_max:
            fields = cpu_max.split()
            if len(fields) == 2 and fields[0] != "max":
                try:
                    quota, period = int(fields[0]), int(fields[1])
                    if period > 0:
                        result["cpu_quota_cores"] = quota / period
                except ValueError:
                    pass
        result["cpuset"] = read_text("/sys/fs/cgroup/cpuset.cpus.effective")
        result["cpuset_cores"] = count_cpu_list(result["cpuset"])
        return result

    memory_limit = read_text("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    memory_current = read_text("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    cpu_quota = read_text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    cpu_period = read_text("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    result["version"] = 1 if memory_limit or cpu_quota else None
    parsed_mem = parse_size_bytes(memory_limit)
    if parsed_mem and parsed_mem < (1 << 60):
        result["memory_limit_bytes"] = parsed_mem
        result["memory_current_bytes"] = parse_size_bytes(memory_current)
        if result["memory_current_bytes"] is not None:
            result["memory_available_bytes"] = max(
                0, parsed_mem - result["memory_current_bytes"]
            )
    try:
        if cpu_quota and cpu_period and int(cpu_quota) > 0 and int(cpu_period) > 0:
            result["cpu_quota_cores"] = int(cpu_quota) / int(cpu_period)
    except ValueError:
        pass
    cpuset_v1 = read_text("/sys/fs/cgroup/cpuset/cpuset.cpus")
    result["cpuset"] = cpuset_v1
    result["cpuset_cores"] = count_cpu_list(cpuset_v1)
    return result


def gpu_info() -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []

    nvidia = run_command([
        "nvidia-smi",
        "--query-gpu=name,memory.total,driver_version",
        "--format=csv,noheader,nounits",
    ])
    if nvidia:
        for line in nvidia.splitlines():
            fields = [part.strip() for part in line.split(",")]
            if fields:
                vram = None
                if len(fields) > 1:
                    try:
                        vram = int(float(fields[1]) * 1024 * 1024)
                    except ValueError:
                        pass
                devices.append({
                    "vendor": "NVIDIA",
                    "model": fields[0],
                    "vram_bytes": vram,
                    "driver": fields[2] if len(fields) > 2 else None,
                })

    rocm = run_command(["rocm-smi", "--showproductname", "--showmeminfo", "vram"])
    if rocm and not devices:
        devices.append({"vendor": "AMD", "model": "ROCm device detected", "details": rocm[:2000]})

    if sys.platform.startswith("linux") and Path("/dev/dri").exists() and not devices:
        render_nodes = sorted(str(path) for path in Path("/dev/dri").glob("renderD*"))
        if render_nodes:
            devices.append({
                "vendor": "Intel/DRM (unverified)",
                "model": "DRM render device detected",
                "render_nodes": render_nodes,
                "vram_bytes": None,
                "note": "The render node does not prove that the selected ASR/LLM runtime can use this GPU.",
            })

    if sys.platform == "win32" and not devices:
        ps = (
            "Get-CimInstance Win32_VideoController | "
            "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress"
        )
        output = run_command(["powershell", "-NoProfile", "-Command", ps])
        if output:
            try:
                import json as _json
                data = _json.loads(output)
                if isinstance(data, dict):
                    data = [data]
                for item in data:
                    devices.append({
                        "vendor": None,
                        "model": item.get("Name"),
                        "vram_bytes": item.get("AdapterRAM"),
                        "driver": item.get("DriverVersion"),
                    })
            except (ValueError, AttributeError):
                pass
    return devices


def disk_info(path: str) -> dict[str, Any]:
    try:
        usage = shutil.disk_usage(path)
        return {
            "path": str(Path(path).resolve()),
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
        }
    except OSError as exc:
        return {"path": path, "error": str(exc)}


def docker_info() -> dict[str, Any]:
    executable = shutil.which("docker")
    if not executable:
        return {"available": False, "version": None, "daemon_reachable": False}
    version = run_command([executable, "version", "--format", "{{.Client.Version}}"])
    daemon = run_command([executable, "info", "--format", "{{.ServerVersion}}"])
    return {
        "available": True,
        "version": version,
        "daemon_reachable": daemon is not None,
        "server_version": daemon,
    }


def build_report(disk_path: str = ".") -> dict[str, Any]:
    cpu = cpu_info()
    memory = memory_info()
    limits = cgroup_info()
    effective_memory = memory.get("available_bytes")
    if limits.get("memory_available_bytes") is not None:
        effective_memory = min(
            effective_memory if effective_memory is not None else limits["memory_available_bytes"],
            limits["memory_available_bytes"],
        )
    elif limits.get("memory_limit_bytes") is not None:
        effective_memory = min(
            effective_memory if effective_memory is not None else limits["memory_limit_bytes"],
            limits["memory_limit_bytes"],
        )

    effective_cpu_cores = cpu.get("logical_cores")
    core_limits = [
        float(value) for value in (limits.get("cpu_quota_cores"), limits.get("cpuset_cores"))
        if isinstance(value, (int, float)) and value > 0
    ]
    if effective_cpu_cores and core_limits:
        effective_cpu_cores = min(float(effective_cpu_cores), min(core_limits))

    return {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "host": {
            "hostname": socket.gethostname(),
            "os": platform.system(),
            "os_release": platform.release(),
            "os_version": platform.version(),
            "python": platform.python_version(),
            "architecture": platform.machine(),
        },
        "cpu": {**cpu, "effective_cpu_cores": effective_cpu_cores},
        "memory": {
            **memory,
            "effective_available_bytes": effective_memory,
        },
        "gpu": gpu_info(),
        "runtime_limits": limits,
        "disk": disk_info(disk_path),
        "docker": docker_info(),
        "notes": [
            "For accurate host capabilities, run this script directly on the host OS.",
            "Inside a container, cgroup limits describe the container budget and may differ from host capacity.",
            "GPU detection is informational; runtime compatibility must be tested separately.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect host resources and runtime limits.")
    parser.add_argument("--disk-path", default=".", help="Path whose disk capacity should be measured.")
    parser.add_argument("--output", help="Write JSON report to this file (stdout by default).")
    args = parser.parse_args()
    report = build_report(args.disk_path)
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
        print(f"Hardware profile written to {target}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
