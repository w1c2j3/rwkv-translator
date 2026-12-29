#!/usr/bin/env python3
"""
Windowless Native Windows Watchdog Daemon for RWKV-7 1.5B Translator.
Runs under `pythonw.exe` with `CREATE_NO_WINDOW` (zero taskbar/console windows),
keeps both `rwkv_lighting_cuda.exe` (:18060) and `gateway.py` (:18080) alive 24/7,
and auto-restarts either child process if it exits unexpectedly.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT / "logs"
DATA_DIR = ROOT / "data"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

PID_FILE = LOGS_DIR / "win_daemon.pid"
STOP_FLAG = LOGS_DIR / "win_daemon.stop"


def find_cuda_exe() -> Path:
    for rel in ("bin/bundle/rwkv_lighting_cuda.exe", "bin/rwkv_lighting_cuda.exe"):
        p = ROOT / rel
        if p.exists():
            return p
    raise FileNotFoundError(f"rwkv_lighting_cuda.exe not found under {ROOT / 'bin'}")


def find_python_console() -> str:
    # sys.executable may be pythonw.exe; prefer sibling python.exe with CREATE_NO_WINDOW for clean stdout logging
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            creationflags=CREATE_NO_WINDOW,
            text=True,
            errors="ignore",
        )
        return str(pid) in out
    except Exception:
        return False


def main() -> None:
    if STOP_FLAG.exists():
        STOP_FLAG.unlink(missing_ok=True)

    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            if old_pid != os.getpid() and is_pid_alive(old_pid):
                return
        except Exception:
            pass

    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    cuda_exe = find_cuda_exe()
    py_exe = find_python_console()
    model_path = ROOT / "models/rwkv7-g1n-1.5b-translator.w8a16.rwkvq"
    vocab_path = ROOT / "assets/rwkv_vocab_v20230424.txt"
    gateway_py = ROOT / "server/gateway.py"

    cuda_cmd = [
        str(cuda_exe),
        "--model-path", str(model_path),
        "--vocab-path", str(vocab_path),
        "--wkv32",
        "--host", "127.0.0.1",
        "--port", "18060",
        "--state-db-path", str(DATA_DIR / "rwkv_sessions.db"),
    ]
    cfg_file = DATA_DIR / "gateway_config.json"

    def build_gw_cmd() -> list[str]:
        host = "127.0.0.1"
        port = "18080"
        api_key = ""
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
                host = str(cfg.get("host") or "127.0.0.1").strip()
                port = str(cfg.get("port") or "18080").strip()
                api_key = str(cfg.get("api_key") or "").strip()
            except Exception:
                pass
        cmd = [
            py_exe,
            str(gateway_py),
            "--host", host,
            "--port", port,
            "--backend", "http://127.0.0.1:18060",
            "--feedback", str(DATA_DIR / "feedback.jsonl"),
            "--cache-db", str(DATA_DIR / "translation_cache.db"),
        ]
        if api_key:
            cmd.extend(["--api-key", api_key])
        return cmd

    cuda_log = open(LOGS_DIR / "cuda_engine.log", "a", encoding="utf-8")
    gw_log = open(LOGS_DIR / "gateway.log", "a", encoding="utf-8")

    cuda_proc: subprocess.Popen | None = None
    gw_proc: subprocess.Popen | None = None

    def server_code_mtime() -> float:
        mt = 0.0
        for fn in ("gateway.py", "manga_ocr_engine.py", "data_glossary.py"):
            p = ROOT / "server" / fn
            if p.exists():
                mt = max(mt, p.stat().st_mtime)
        if cfg_file.exists():
            mt = max(mt, cfg_file.stat().st_mtime)
        return mt

    last_gw_mtime = server_code_mtime()

    try:
        while not STOP_FLAG.exists():
            if cuda_proc is None or cuda_proc.poll() is not None:
                cuda_proc = subprocess.Popen(
                    cuda_cmd,
                    cwd=str(ROOT),
                    stdout=cuda_log,
                    stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                )
                time.sleep(2.0)

            cur_mtime = server_code_mtime()
            if gw_proc is not None and gw_proc.poll() is None and cur_mtime > last_gw_mtime:
                try:
                    gw_proc.terminate()
                    gw_proc.wait(timeout=3)
                except Exception:
                    try:
                        gw_proc.kill()
                    except Exception:
                        pass
                gw_proc = None
                last_gw_mtime = cur_mtime

            if gw_proc is None or gw_proc.poll() is not None:
                last_gw_mtime = cur_mtime
                gw_proc = subprocess.Popen(
                    build_gw_cmd(),
                    cwd=str(ROOT),
                    stdout=gw_log,
                    stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                )

            for _ in range(10):
                if STOP_FLAG.exists():
                    break
                time.sleep(0.5)
    finally:
        for p in (gw_proc, cuda_proc):
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=4)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        cuda_log.close()
        gw_log.close()
        PID_FILE.unlink(missing_ok=True)
        STOP_FLAG.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
