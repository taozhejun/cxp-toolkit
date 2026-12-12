"""Portable discovery for CX-Programmer, Python runtimes, and optional KBase COM."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent


def _winreg_cxp_paths() -> list[Path]:
    paths: list[Path] = []
    try:
        import winreg
    except ImportError:
        return paths
    reg_locations = [
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\OMRON\CX-Programmer'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\OMRON\CX-Programmer'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\CX-P.exe'),
    ]
    for hive, subkey in reg_locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                for value_name in ('', 'InstallDir', 'Path', 'InstallPath'):
                    try:
                        val, _ = winreg.QueryValueEx(key, value_name)
                    except OSError:
                        continue
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip().strip('"'))
                        paths.append(p if p.name.lower() == 'cx-p.exe' else p / 'CX-P.exe')
        except OSError:
            continue
    return paths


def find_cxp_exe(explicit: str | Path | None = None) -> Path:
    """Locate CX-P.exe via explicit arg, CXP_EXE env var, registry, PATH, or common dirs."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_val = os.environ.get('CXP_EXE')
    if env_val:
        candidates.append(Path(env_val))
    candidates.extend(_winreg_cxp_paths())
    which_cxp = shutil.which('CX-P.exe')
    if which_cxp:
        candidates.append(Path(which_cxp))
    for drive in ('C:', 'D:', 'E:'):
        for rel in (
            r'Program Files (x86)\OMRON\CX-One\CX-Programmer\CX-P.exe',
            r'Program Files\OMRON\CX-One\CX-Programmer\CX-P.exe',
            r'OMRON\CX-One\CX-Programmer\CX-P.exe',
        ):
            candidates.append(Path(drive + '\\') / rel)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        'CX-P.exe not found. Set the CXP_EXE environment variable or pass --cxp-exe.'
    )


def find_py32(explicit: str | Path | None = None) -> Path | None:
    """Locate a 32-bit Python executable for COM / Win32 native helpers."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_val = os.environ.get('CXP_PY32')
    if env_val:
        candidates.append(Path(env_val))
    candidates.extend([
        WORKSPACE / 'py32' / 'python.exe',
        ROOT / 'py32' / 'python.exe',
    ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def validate_instructions_with_kbase(plc: str, cpu: str, instructions: list[tuple[str, str]],
                                     *, py32: str | Path | None = None) -> dict:
    """Optional KBaseEngine COM instruction-syntax validation via 32-bit Python.

    Never fails hard if 32-bit Python or OMRON KBase COM is unavailable; returns
    a structured status dict so callers can record diagnostics cleanly.
    """
    exe = find_py32(py32)
    if exe is None:
        return {'available': False, 'reason': '32-bit Python (py32) not found', 'issues': []}
    script = (
        'import json, sys\n'
        'sys.path.insert(0, sys.argv[1])\n'
        'from cxp_com import KBaseEngine\n'
        'payload = json.loads(sys.stdin.read())\n'
        'kb = KBaseEngine(payload["plc"], payload["cpu"])\n'
        'issues = []\n'
        'for loc, line in payload["instructions"]:\n'
        '    parts = line.strip().split(None, 1)\n'
        '    if not parts: continue\n'
        '    op = parts[0]\n'
        '    operands = parts[1] if len(parts) > 1 else ""\n'
        '    ok, err, warn = kb.validate(op, operands)\n'
        '    if not ok:\n'
        '        issues.append({"level": "error", "location": loc, "instruction": line, "message": err})\n'
        '    elif warn:\n'
        '        issues.append({"level": "warning", "location": loc, "instruction": line, "message": warn})\n'
        'print(json.dumps({"available": True, "checked": len(payload["instructions"]), "issues": issues}, ensure_ascii=False))\n'
    )
    payload = json.dumps({'plc': plc, 'cpu': cpu, 'instructions': instructions}, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [str(exe), '-c', script, str(ROOT)],
            input=payload, text=True, capture_output=True, timeout=30, encoding='utf-8',
        )
    except Exception as exc:
        return {'available': False, 'reason': str(exc), 'issues': []}
    if proc.returncode != 0:
        return {'available': False, 'reason': (proc.stderr or proc.stdout).strip(), 'issues': []}
    try:
        return json.loads(proc.stdout.strip())
    except json.JSONDecodeError as exc:
        return {'available': False, 'reason': f'Invalid KBase output: {exc}', 'issues': []}
