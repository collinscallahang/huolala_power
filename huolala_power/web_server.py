from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import Request, urlopen

from openpyxl import load_workbook

from .excel_io import identify_fields, row_values
from .models import FieldMap
from .rules import load_vehicle_rules


ROOT = Path(os.environ.get("HUOLALA_POWER_DATA_DIR") or Path(__file__).resolve().parents[1])
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
WEB_DIR = Path(__file__).resolve().with_name("web")
DEFAULT_RULES = ROOT / "config" / "vehicle_rules.csv"
if not DEFAULT_RULES.exists():
    DEFAULT_RULES = BUNDLE_ROOT / "config" / "vehicle_rules.csv"
LOG_DIR = ROOT / "logs"
UPLOAD_DIR = ROOT / "uploads"
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}


@dataclass
class WebJob:
    id: str
    excel: str
    sheet: str | None
    start_row: int
    rows: int
    strategy: str
    max_vehicles: int | None
    cdp_url: str | None
    no_login_prompt: bool
    refresh_before_run: bool
    status: str = "queued"
    started_at: str = ""
    finished_at: str = ""
    stdout_log: str = ""
    stderr_log: str = ""
    result_excel: str = ""
    login_confirm_file: str = ""
    error: str = ""
    return_code: int | None = None
    process: subprocess.Popen[str] | None = field(default=None, repr=False, compare=False)


class UserFacingError(Exception):
    pass


class WebState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, WebJob] = {}

    def add(self, job: WebJob) -> None:
        with self.lock:
            self.jobs[job.id] = job

    def get(self, job_id: str) -> WebJob | None:
        with self.lock:
            return self.jobs.get(job_id)

    def active_job(self) -> WebJob | None:
        with self.lock:
            for job in self.jobs.values():
                if job.status in {"queued", "refreshing", "running", "paused"}:
                    return job
        return None


STATE = WebState()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="货拉拉批量报价网页控制台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--replace-existing",
        dest="replace_existing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Stop any previous web server instance on the same port before starting.",
    )
    args = parser.parse_args(argv)

    LOG_DIR.mkdir(exist_ok=True)
    guard = ServerInstanceGuard(args.host, args.port, replace_existing=args.replace_existing)
    guard.activate()
    try:
        server = ThreadingHTTPServer((args.host, args.port), QuoteWebHandler)
    except OSError:
        if not args.replace_existing:
            guard.release()
            raise
        guard.replace_port_listeners()
        time.sleep(0.8)
        server = ThreadingHTTPServer((args.host, args.port), QuoteWebHandler)
    print(f"货拉拉报价网页已启动: http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
        guard.release()
    return 0


class ServerInstanceGuard:
    def __init__(self, host: str, port: int, *, replace_existing: bool) -> None:
        self.host = host
        self.port = port
        self.replace_existing = replace_existing
        safe_host = re.sub(r"[^A-Za-z0-9_.-]+", "_", host)
        self.lock_path = ROOT / ".runtime" / f"web_server_{safe_host}_{port}.lock"
        self.pid = os.getpid()

    def activate(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.replace_existing:
            old_pid = self._read_lock_pid()
            if old_pid and old_pid != self.pid:
                terminate_process_tree(old_pid)
            self.replace_port_listeners()
        else:
            old_pid = self._read_lock_pid()
            if old_pid and is_process_running(old_pid) and old_pid != self.pid:
                raise RuntimeError(f"web server already running, pid={old_pid}")
        self.lock_path.write_text(str(self.pid), encoding="utf-8")

    def replace_port_listeners(self) -> None:
        for old_pid in find_port_listener_pids(self.port):
            if old_pid != self.pid:
                terminate_process_tree(old_pid)
        deadline = time.time() + 5
        while time.time() < deadline:
            listeners = [pid for pid in find_port_listener_pids(self.port) if pid != self.pid]
            if not listeners:
                return
            time.sleep(0.2)

    def release(self) -> None:
        try:
            if self._read_lock_pid() == self.pid:
                self.lock_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _read_lock_pid(self) -> int | None:
        try:
            return int(self.lock_path.read_text(encoding="utf-8").strip())
        except Exception:
            return None


def find_port_listener_pids(port: int) -> set[int]:
    if sys.platform.startswith("win"):
        return find_port_listener_pids_windows(port)
    return set()


def find_port_listener_pids_windows(port: int) -> set[int]:
    try:
        completed = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=8,
            check=False,
        )
    except Exception:
        return set()

    pids: set[int] = set()
    port_text = str(port)
    for line in completed.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local_address, state, pid_text = parts[1], parts[3].upper(), parts[-1]
        if state != "LISTENING":
            continue
        if local_address.rsplit(":", 1)[-1] != port_text:
            continue
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid > 0:
            pids.add(pid)
    return pids


def is_process_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        if sys.platform.startswith("win"):
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="ignore",
                check=False,
            )
            return str(pid) in completed.stdout
        return False


def terminate_process_tree(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    if sys.platform.startswith("win"):
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if is_process_running(pid):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass


class QuoteWebHandler(BaseHTTPRequestHandler):
    server_version = "HuolalaQuoteWeb/0.1"

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            if parsed.path in {"/", "/.", "/./"}:
                self._send_file(WEB_DIR / "index.html")
                return
            if parsed.path == "/api/defaults":
                self._send_json(defaults_payload())
                return
            if parsed.path == "/api/active-job":
                self._send_json(active_job_payload())
                return
            if parsed.path.startswith("/api/jobs/"):
                job_id = parsed.path.removeprefix("/api/jobs/").strip("/")
                self._send_json(job_payload(job_id))
                return
            static_path = WEB_DIR / unquote(parsed.path.lstrip("/"))
            web_root = WEB_DIR.resolve()
            if static_path.is_file() and static_path.resolve().is_relative_to(web_root):
                self._send_file(static_path)
                return
            self._send_error(HTTPStatus.NOT_FOUND, "未找到页面")
        except UserFacingError as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"页面异常: {exc}")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/upload-excel":
                self._send_json(upload_excel(self, parsed))
                return
            payload = self._read_json()
            if parsed.path == "/api/preview":
                self._send_json(preview_payload(payload))
                return
            if parsed.path == "/api/run":
                self._send_json(start_job(payload))
                return
            if parsed.path == "/api/choose-excel":
                self._send_json(choose_excel(payload))
                return
            if parsed.path == "/api/open-huolala":
                self._send_json(open_huolala_page(payload))
                return
            if parsed.path.startswith("/api/jobs/") and parsed.path.endswith("/pause"):
                job_id = parsed.path.removeprefix("/api/jobs/").removesuffix("/pause").strip("/")
                self._send_json(pause_job(job_id))
                return
            if parsed.path.startswith("/api/jobs/") and parsed.path.endswith("/resume"):
                job_id = parsed.path.removeprefix("/api/jobs/").removesuffix("/resume").strip("/")
                self._send_json(resume_job(job_id))
                return
            if parsed.path.startswith("/api/jobs/") and parsed.path.endswith("/confirm-login"):
                job_id = parsed.path.removeprefix("/api/jobs/").removesuffix("/confirm-login").strip("/")
                self._send_json(confirm_job_login(job_id))
                return
            if parsed.path.startswith("/api/jobs/") and parsed.path.endswith("/cancel"):
                job_id = parsed.path.removeprefix("/api/jobs/").removesuffix("/cancel").strip("/")
                self._send_json(cancel_job(job_id))
                return
            if parsed.path == "/api/open":
                self._send_json(open_path(payload))
                return
            self._send_error(HTTPStatus.NOT_FOUND, "未找到接口")
        except UserFacingError as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"接口异常: {exc}")

    def log_message(self, format: str, *args: Any) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] {format % args}", flush=True)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise UserFacingError("请求 JSON 格式不正确") from exc

    def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        if not path.exists():
            self._send_error(HTTPStatus.NOT_FOUND, "文件不存在")
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", MIME_TYPES.get(path.suffix, "application/octet-stream"))
        if path.suffix in {".html", ".css", ".js"}:
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: HTTPStatus, message: str) -> None:
        self._send_json({"ok": False, "error": message}, status=status)


def defaults_payload() -> dict[str, Any]:
    samples: list[str] = []
    for directory in (ROOT / "input",):
        if directory.exists():
            paths = [path for path in directory.glob("*.xlsx") if not path.name.startswith("~$")]
            paths.sort(key=lambda item: item.name)
            samples.extend(str(path) for path in paths)
    rules = load_vehicle_rules(DEFAULT_RULES) if DEFAULT_RULES.exists() else ()
    active = STATE.active_job()
    return {
        "ok": True,
        "rules": str(DEFAULT_RULES),
        "rule_count": len(rules),
        "enabled_rule_count": sum(1 for rule in rules if rule.enabled),
        "log_dir": str(LOG_DIR),
        "samples": samples[:30],
        "default_cdp_url": "",
        "active_job": detailed_job(active) if active else None,
    }


def active_job_payload() -> dict[str, Any]:
    active = STATE.active_job()
    return {"ok": True, "job": detailed_job(active) if active else None}


def upload_excel(handler: QuoteWebHandler, parsed) -> dict[str, Any]:
    query = parse_qs(parsed.query)
    raw_name = clean_text((query.get("name") or [""])[0])
    filename = Path(unquote(raw_name)).name or "uploaded.xlsx"
    suffix = Path(filename).suffix.lower()
    if suffix not in {".xlsx", ".xlsm"}:
        raise UserFacingError("只支持 .xlsx 或 .xlsm")

    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        raise UserFacingError("上传文件为空")

    data = handler.rfile.read(length)
    if not data:
        raise UserFacingError("上传文件为空")

    UPLOAD_DIR.mkdir(exist_ok=True)
    stem = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", Path(filename).stem).strip("._") or "uploaded"
    target = UPLOAD_DIR / f"{stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{suffix}"
    target.write_bytes(data)
    return {"ok": True, "path": str(target), "filename": filename, "size": len(data)}


def preview_payload(payload: dict[str, Any]) -> dict[str, Any]:
    excel = require_existing_excel(payload.get("excel"))
    sheet_name = clean_text(payload.get("sheet")) or None
    rules_path = Path(clean_text(payload.get("rules")) or DEFAULT_RULES)
    if not rules_path.exists():
        raise UserFacingError(f"车型规则不存在: {rules_path}")

    rules = load_vehicle_rules(rules_path)
    workbook = load_workbook(excel, data_only=False)
    sheet = workbook[sheet_name] if sheet_name else workbook.active
    try:
        field_map = identify_fields(sheet, rules)
    except ValueError as exc:
        raise UserFacingError(f"字段识别失败：{exc}") from exc
    sample_rows = []
    for row_number in range(field_map.data_start_row, sheet.max_row + 1):
        values = row_values(sheet, row_number, field_map)
        sample_rows.append({"row": row_number, **values})

    return {
        "ok": True,
        "excel": str(excel),
        "sheet_names": workbook.sheetnames,
        "field_map": field_map_payload(field_map),
        "row_count": max(0, sheet.max_row - field_map.data_start_row + 1),
        "max_row": sheet.max_row,
        "sample_rows": sample_rows,
        "preview_rows": preview_rows_payload(field_map),
        "rules": {
            "path": str(rules_path),
            "count": len(rules),
            "enabled_count": sum(1 for rule in rules if rule.enabled),
            "matched_vehicle_count": len(field_map.vehicle_columns),
        },
    }


def start_job(payload: dict[str, Any]) -> dict[str, Any]:
    active = STATE.active_job()
    if active:
        raise UserFacingError(f"已有任务正在运行: {active.id}")

    excel = require_existing_excel(payload.get("excel"))
    sheet = clean_text(payload.get("sheet")) or None
    start_row = parse_int(payload.get("start_row"), 3, "起始行")
    rows = parse_int(payload.get("rows"), 10, "行数")
    strategy = clean_text(payload.get("strategy")) or "only_blank"
    if strategy not in {"only_blank", "all", "failed"}:
        raise UserFacingError("复跑策略不正确")
    max_vehicles = parse_optional_int(payload.get("max_vehicles"), "车型数")
    cdp_url = clean_text(payload.get("cdp_url")) or None
    no_login_prompt = bool(payload.get("no_login_prompt", False))
    refresh_before_run = bool(payload.get("refresh_before_run", False))

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job = WebJob(
        id=f"job_{stamp}",
        excel=str(excel),
        sheet=sheet,
        start_row=start_row,
        rows=rows,
        strategy=strategy,
        max_vehicles=max_vehicles,
        cdp_url=cdp_url,
        no_login_prompt=no_login_prompt,
        refresh_before_run=refresh_before_run,
        stdout_log=str(LOG_DIR / f"web_{stamp}.out.log"),
        stderr_log=str(LOG_DIR / f"web_{stamp}.err.log"),
        login_confirm_file=str(ROOT / ".runtime" / "login_confirm" / f"{stamp}.ok"),
    )
    STATE.add(job)
    threading.Thread(target=run_job, args=(job,), daemon=True).start()
    return {"ok": True, "job": public_job(job)}


def cancel_job(job_id: str) -> dict[str, Any]:
    job = STATE.get(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    if job.process and job.status in {"running", "paused"}:
        if job.status == "paused":
            try:
                set_process_paused(job.process, False)
            except Exception:
                pass
        job.process.terminate()
        job.status = "cancelled"
        job.finished_at = datetime.now().isoformat(timespec="seconds")
    elif job.status in {"queued", "refreshing"}:
        job.status = "cancelled"
        job.finished_at = datetime.now().isoformat(timespec="seconds")
    return {"ok": True, "job": public_job(job)}


def pause_job(job_id: str) -> dict[str, Any]:
    job = STATE.get(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    if job.status == "paused":
        return {"ok": True, "job": public_job(job)}
    if job.status != "running" or not job.process:
        raise UserFacingError("当前阶段暂不能暂停，请等任务开始运行后再暂停")
    set_process_paused(job.process, True)
    job.status = "paused"
    return {"ok": True, "job": public_job(job)}


def resume_job(job_id: str) -> dict[str, Any]:
    job = STATE.get(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    if job.status == "running":
        return {"ok": True, "job": public_job(job)}
    if job.status != "paused" or not job.process:
        raise UserFacingError("当前任务没有处于暂停状态")
    set_process_paused(job.process, False)
    job.status = "running"
    return {"ok": True, "job": public_job(job)}


def confirm_job_login(job_id: str) -> dict[str, Any]:
    job = STATE.get(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    if not job.login_confirm_file:
        raise UserFacingError("当前任务不需要登录确认")
    path = Path(job.login_confirm_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    return {"ok": True, "job": public_job(job)}


def set_process_paused(process: subprocess.Popen[str], paused: bool) -> None:
    if process.poll() is not None:
        raise UserFacingError("任务进程已结束，不能暂停或继续")
    if sys.platform.startswith("win"):
        set_windows_process_paused(process.pid, paused)
        return
    import signal

    os.kill(process.pid, signal.SIGSTOP if paused else signal.SIGCONT)


def set_windows_process_paused(pid: int, paused: bool) -> None:
    import ctypes
    from ctypes import wintypes

    process_suspend_resume = 0x0800
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    function_name = "NtSuspendProcess" if paused else "NtResumeProcess"
    function = getattr(ntdll, function_name)
    function.argtypes = [wintypes.HANDLE]
    function.restype = wintypes.LONG

    handle = kernel32.OpenProcess(process_suspend_resume, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        status = function(handle)
        if status != 0:
            raise OSError(status, f"{function_name} failed")
    finally:
        kernel32.CloseHandle(handle)


def run_job(job: WebJob) -> None:
    job.started_at = datetime.now().isoformat(timespec="seconds")
    try:
        if job.refresh_before_run and job.cdp_url:
            job.status = "refreshing"
            refresh_order_page(job.cdp_url)
        if job.status == "cancelled":
            return
        job.status = "running"
        command = prototype_runner_command(
            [
                "--excel",
                job.excel,
                "--start-row",
                str(job.start_row),
                "--rows",
                str(job.rows),
                "--strategy",
                job.strategy,
            ]
        )
        if job.sheet:
            command.extend(["--sheet", job.sheet])
        if job.max_vehicles is not None:
            command.extend(["--max-vehicles", str(job.max_vehicles)])
        if job.cdp_url:
            command.extend(["--cdp-url", job.cdp_url])
        if job.login_confirm_file:
            command.extend(["--login-confirm-file", job.login_confirm_file])
        if job.no_login_prompt:
            command.append("--no-login-prompt")

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        with open(job.stdout_log, "w", encoding="utf-8") as stdout, open(job.stderr_log, "w", encoding="utf-8") as stderr:
            job.process = subprocess.Popen(
                command,
                cwd=str(ROOT),
                stdout=stdout,
                stderr=stderr,
                text=True,
                env=env,
            )
            job.return_code = job.process.wait()
        result_excel = parse_result_path(Path(job.stdout_log), Path(job.stderr_log))
        if result_excel:
            job.result_excel = result_excel
        if job.status != "cancelled":
            job.status = "succeeded" if job.return_code == 0 else "failed"
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
    finally:
        job.finished_at = datetime.now().isoformat(timespec="seconds")
        job.process = None


def prototype_runner_command(args: list[str]) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker-prototype", *args]
    return [
        sys.executable,
        "-X",
        "utf8",
        "-u",
        "-m",
        "huolala_power.prototype_real_run",
        *args,
    ]


def refresh_order_page(cdp_url: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        pages = list(context.pages)
        huolala_pages = [page for page in pages if "huolala.cn" in page.url]
        page = huolala_pages[-1] if huolala_pages else pages[-1] if pages else context.new_page()
        page.reload(wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)


def choose_excel(payload: dict[str, Any]) -> dict[str, Any]:
    default_dir = ROOT
    current_text = clean_text(payload.get("current"))
    current = Path(current_text) if current_text else default_dir
    initial_dir = current.parent if current.suffix else current
    if not initial_dir.exists():
        initial_dir = default_dir if default_dir.exists() else ROOT

    if sys.platform.startswith("win"):
        selected = choose_excel_windows(initial_dir)
        return {"ok": True, "path": selected}

    selected = choose_excel_tk(initial_dir)
    return {"ok": True, "path": selected}


def choose_excel_windows(initial_dir: Path) -> str:
    script = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = '选择 Excel 文件'
$dialog.InitialDirectory = $args[0]
$dialog.Filter = 'Excel 文件 (*.xlsx;*.xlsm)|*.xlsx;*.xlsm|所有文件 (*.*)|*.*'
$dialog.Multiselect = $false
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.WindowState = [System.Windows.Forms.FormWindowState]::Minimized
$owner.Show()
$owner.Activate()
try {
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        Write-Output $dialog.FileName
    }
} finally {
    $owner.Close()
    $owner.Dispose()
}
"""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", script, str(initial_dir)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except Exception as exc:
        raise UserFacingError(f"无法打开文件选择窗口: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.strip() or "PowerShell 文件选择窗口打开失败"
        raise UserFacingError(message)
    return result.stdout.strip()


def choose_excel_tk(initial_dir: Path) -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:
        raise UserFacingError(f"无法打开文件选择窗口: {exc}") from exc

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askopenfilename(
            title="选择 Excel 文件",
            initialdir=str(initial_dir),
            filetypes=[("Excel 文件", "*.xlsx *.xlsm"), ("所有文件", "*.*")],
            parent=root,
        )
    finally:
        root.destroy()
    return selected


def open_huolala_page(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "登录入口已合并到“开始”。请添加 Excel 后直接点击开始，工具会自动打开货拉拉页面并等待你确认登录。",
    }


def cdp_open_url(cdp_url: str, target_url: str) -> None:
    new_tab_url = cdp_url.rstrip("/") + "/json/new?" + quote(target_url, safe="")
    request = Request(new_tab_url, method="PUT")
    with urlopen(request, timeout=3) as response:
        if response.status not in {200, 201}:
            raise UserFacingError(f"无法在受控浏览器打开货拉拉页面: HTTP {response.status}")


def cdp_endpoint_ready(cdp_url: str, timeout_seconds: int = 8) -> bool:
    deadline = time.time() + timeout_seconds
    version_url = cdp_url.rstrip("/") + "/json/version"
    while time.time() < deadline:
        try:
            with urlopen(version_url, timeout=1) as response:
                return response.status == 200
        except Exception:
            time.sleep(0.35)
    return False


def open_path(payload: dict[str, Any]) -> dict[str, Any]:
    path = Path(clean_text(payload.get("path")))
    mode = clean_text(payload.get("mode")) or "file"
    if not path.exists():
        raise UserFacingError(f"路径不存在: {path}")
    if sys.platform.startswith("win"):
        if mode == "folder":
            if path.is_dir():
                subprocess.Popen(["explorer", str(path)])
            else:
                subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(path)  # type: ignore[attr-defined]
    else:
        target = path.parent if mode == "folder" else path
        subprocess.Popen(["xdg-open", str(target)])
    return {"ok": True}


def job_payload(job_id: str) -> dict[str, Any]:
    job = STATE.get(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    return {"ok": True, "job": detailed_job(job)}


def detailed_job(job: WebJob) -> dict[str, Any]:
    refresh_result_path(job)
    payload = public_job(job)
    payload["progress"] = parse_progress(Path(job.stderr_log), job.start_row, job.rows)
    payload["stdout_tail"] = read_tail(Path(job.stdout_log))
    payload["stderr_tail"] = read_tail(Path(job.stderr_log))
    payload["activity_log"] = friendly_log(Path(job.stderr_log), Path(job.stdout_log), job.error)
    return payload


def public_job(job: WebJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "excel": job.excel,
        "sheet": job.sheet,
        "start_row": job.start_row,
        "rows": job.rows,
        "strategy": job.strategy,
        "max_vehicles": job.max_vehicles,
        "cdp_url": job.cdp_url,
        "no_login_prompt": job.no_login_prompt,
        "refresh_before_run": job.refresh_before_run,
        "status": job.status,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "stdout_log": job.stdout_log,
        "stderr_log": job.stderr_log,
        "result_excel": job.result_excel,
        "login_confirm_file": job.login_confirm_file,
        "error": job.error,
        "return_code": job.return_code,
    }


def refresh_result_path(job: WebJob) -> None:
    if job.result_excel:
        return
    result_excel = parse_result_path(Path(job.stdout_log), Path(job.stderr_log))
    if result_excel:
        job.result_excel = result_excel


def parse_progress(log_path: Path, start_row: int, rows: int) -> dict[str, Any]:
    text = read_text(log_path)
    saved_rows = {int(item) for item in re.findall(r"行\s+(\d+)\s+已保存", text)}
    started_rows = [int(item) for item in re.findall(r"开始处理行\s+(\d+)", text)]
    row_matches = re.findall(r"开始处理行\s+(\d+)\s+供应商=(.*)", text)
    vehicle_matches = re.findall(r"行\s+(\d+)\s+车型\s+(.+?)\s+开始报价", text)
    current_row = started_rows[-1] if started_rows else None
    current_row_index = None
    if current_row is not None:
        current_row_index = max(1, min(rows, current_row - start_row + 1))

    current_vehicle = ""
    for row_text, vehicle in vehicle_matches:
        if current_row is None or int(row_text) == current_row:
            current_vehicle = vehicle.strip()

    completed_rows = len(saved_rows)
    progress_units = float(completed_rows)
    if current_row_index is not None:
        progress_units = max(progress_units, current_row_index - 0.2)
    percent = round(min(100, 100 * progress_units / max(rows, 1)), 1)
    if completed_rows < rows:
        percent = min(percent, 99.0)

    return {
        "start_row": start_row,
        "rows": rows,
        "current_row": current_row,
        "current_row_index": current_row_index,
        "current_supplier": row_matches[-1][1].strip() if row_matches else "",
        "current_vehicle": current_vehicle,
        "saved_rows": completed_rows,
        "started_rows": len(set(started_rows)),
        "last_saved_row": max(saved_rows) if saved_rows else None,
        "quote_count": len(re.findall(r"quote_read", text)),
        "failed_rows": len(re.findall(r"row_failed|地址或报价流程失败", text)),
        "percent": percent,
    }


def parse_result_path(stdout_log: Path, stderr_log: Path) -> str:
    text = read_text(stdout_log) + "\n" + read_text(stderr_log)
    matches = [item.strip().strip('"') for item in re.findall(r"(?:结果文件|运行结束|输出 Excel):\s*(.+?\.xlsx)", text)]
    if not matches:
        return ""
    existing = [item for item in matches if Path(item).exists()]
    return existing[-1] if existing else matches[-1]


def read_tail(path: Path, limit: int = 7000) -> str:
    text = read_text(path)
    return text[-limit:]


def read_text(path: Path) -> str:
    if not path.exists():
        return ""
    data = path.read_bytes()
    if not data:
        return ""
    candidates: list[tuple[int, int, str]] = []
    for order, encoding in enumerate(("utf-8", "gb18030", "gbk")):
        text = data.decode(encoding, errors="replace")
        candidates.append((text.count("\ufffd"), order, text))
    return min(candidates, key=lambda item: (item[0], item[1]))[2].lstrip("\ufeff")


def friendly_log(stderr_log: Path, stdout_log: Path, error: str = "") -> str:
    text = read_text(stderr_log)
    lines: list[str] = []
    seen: set[str] = set()

    def add(message: str) -> None:
        message = " ".join(str(message or "").split())
        if not message or message in seen:
            return
        seen.add(message)
        lines.append(message)

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        message = line.split("[INFO]", 1)[-1].split("[ERROR]", 1)[-1].strip()

        if "输出 Excel:" in message:
            add("已创建结果副本：" + message.split("输出 Excel:", 1)[1].strip())
        elif "browser_started" in message:
            add("已打开货拉拉企业版页面。")
        elif "login_waiting_for_web_confirmation" in message:
            add("等待你在货拉拉页面登录，然后回到工具点击“已成功登录，继续”。")
        elif "login_confirmed_by_web" in message:
            add("已确认登录，开始接管货拉拉页面。")
        elif "order_page_ready" in message:
            add("货拉拉同城下单页已准备好。")
        elif match := re.search(r"开始处理行\s+(\d+)\s+供应商=(.*)", message):
            add(f"第 {match.group(1)} 行：开始处理 {match.group(2).strip()}")
        elif "发货城市由网页根据发货地址自动识别" in message:
            add("正在填写发货地址。")
        elif "发货地址已选择" in message:
            add("发货地址已确认，继续填写到货地址。")
        elif "收货地址已选择" in message:
            add("到货地址已确认，开始查询报价。")
        elif match := re.search(r"address_filled kind='(from|to)'.*?final='([^']*)'.*?score=([0-9.]+)", message):
            label = "发货地址" if match.group(1) == "from" else "到货地址"
            add(f"{label}最终选中：{match.group(2)}；相似度 {match.group(3)}")
        elif match := re.search(r"行\s+(\d+)\s+车型\s+(.+?)\s+开始报价", message):
            add(f"第 {match.group(1)} 行：开始查询车型 {match.group(2)}")
        elif match := re.search(r"vehicle_selected.*?web_length='([^']*)'.*?checked_requirements=\[([^\]]*)\]", message):
            requirements = _clean_list_text(match.group(2)) or "默认要求"
            add(f"车型已选择：车长 {match.group(1)}；车型要求 {requirements}")
        elif match := re.search(r"quote_read.*?distance=([0-9.]+).*?price=([0-9.]+)", message):
            add(f"读取到报价：总里程 {match.group(1)} 公里；运费一口价 {match.group(2)} 元")
        elif match := re.search(r"报价成功：行\s*(\d+)，车型=(.*?)，总里程=([0-9.]+)，运费一口价=([0-9.]+)", message):
            add(f"第 {match.group(1)} 行 {match.group(2)}：总里程 {match.group(3)} 公里，运费一口价 {match.group(4)} 元")
        elif match := re.search(r"行\s+(\d+)\s+已保存", message):
            add(f"第 {match.group(1)} 行已保存到结果文件。")
        elif match := re.search(r"运行结束:\s*(.+)", message):
            add("运行结束，结果文件：" + match.group(1).strip())
        elif "接口请求超时" in message:
            add("货拉拉接口请求超时，本次报价没有读取到有效价格。")
        elif "地址或报价流程失败" in message:
            add("当前行处理失败，失败原因已写入结果文件。")

    stdout = read_text(stdout_log)
    if "结果文件:" in stdout:
        result = re.findall(r"结果文件:\s*(.+?\.xlsx)", stdout)
        if result:
            add("结果文件已生成：" + result[-1].strip())
    if error:
        add("任务异常：" + error)
    return "\n".join(lines[-160:])


def _clean_list_text(value: str) -> str:
    return "、".join(re.findall(r"'([^']+)'", value))


def field_map_payload(field_map: FieldMap) -> dict[str, Any]:
    return {
        "sheet_name": field_map.sheet_name,
        "header_row": field_map.header_row,
        "data_start_row": field_map.data_start_row,
        "supplier_col": field_map.supplier_col,
        "from_address_col": field_map.from_address_col,
        "to_address_col": field_map.to_address_col,
        "distance_col": field_map.distance_col,
        "address_error_col": field_map.address_error_col,
        "vehicle_columns": [
            {
                "column_index": vehicle.column_index,
                "column_letter": vehicle.column_letter,
                "header": vehicle.header,
                "web_length": vehicle.rule.web_length,
                "web_requirements": list(vehicle.rule.web_requirements),
            }
            for vehicle in field_map.vehicle_columns
        ],
    }


def preview_rows_payload(field_map: FieldMap) -> list[dict[str, Any]]:
    rows = [
        {"type": "供应商名称", "column": field_map.supplier_col, "header": "供应商名称", "mapping": "必需字段", "status": "已识别"},
        {"type": "发货地址", "column": field_map.from_address_col, "header": "发货地址", "mapping": "必需字段", "status": "已识别"},
        {"type": "到货地址", "column": field_map.to_address_col, "header": "到货地址", "mapping": "必需字段", "status": "已识别"},
        {"type": "距离", "column": field_map.distance_col, "header": "距离", "mapping": "必需字段", "status": "已识别"},
    ]
    for vehicle in field_map.vehicle_columns:
        requirements = "、".join(vehicle.rule.web_requirements) or "未指定"
        rows.append(
            {
                "type": "车型价格列",
                "column": vehicle.column_index,
                "header": vehicle.header,
                "mapping": f"{vehicle.rule.web_length} / {requirements}",
                "status": "会处理",
            }
        )
    if field_map.address_error_col:
        rows.append(
            {
                "type": "地址错误分析",
                "column": field_map.address_error_col,
                "header": "地址错误分析",
                "mapping": "已有列",
                "status": "写入分析",
            }
        )
    else:
        rows.append(
            {
                "type": "地址错误分析",
                "column": "-",
                "header": "地址错误分析",
                "mapping": "运行时添加到最后一列",
                "status": "待创建",
            }
        )
    return rows


def require_existing_excel(value: object) -> Path:
    text = clean_text(value)
    if not text:
        raise UserFacingError("请填写 Excel 路径")
    path = Path(text)
    if not path.exists():
        raise UserFacingError(f"Excel 不存在: {path}")
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise UserFacingError("只支持 .xlsx 或 .xlsm")
    return path


def clean_text(value: object) -> str:
    return str(value or "").strip().strip('"')


def parse_int(value: object, default: int, label: str) -> int:
    text = clean_text(value)
    if not text:
        return default
    try:
        number = int(text)
    except ValueError as exc:
        raise UserFacingError(f"{label}必须是整数") from exc
    if number <= 0:
        raise UserFacingError(f"{label}必须大于 0")
    return number


def parse_optional_int(value: object, label: str) -> int | None:
    text = clean_text(value)
    if not text:
        return None
    return parse_int(text, 1, label)


if __name__ == "__main__":
    raise SystemExit(main())
