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
from urllib.parse import unquote, urlparse

from openpyxl import load_workbook

from .excel_io import identify_fields, row_values
from .rules import load_vehicle_rules


ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = Path(__file__).resolve().with_name("web")
DEFAULT_RULES = ROOT / "config" / "vehicle_rules.csv"
LOG_DIR = ROOT / "logs"
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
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
    error: str = ""
    return_code: int | None = None
    process: subprocess.Popen[str] | None = field(default=None, repr=False, compare=False)


class WebState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, WebJob] = {}

    def add_job(self, job: WebJob) -> None:
        with self.lock:
            self.jobs[job.id] = job

    def get_job(self, job_id: str) -> WebJob | None:
        with self.lock:
            return self.jobs.get(job_id)

    def active_job(self) -> WebJob | None:
        with self.lock:
            for job in self.jobs.values():
                if job.status in {"queued", "refreshing", "running"}:
                    return job
        return None


STATE = WebState()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="货拉拉批量报价网页控制台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    LOG_DIR.mkdir(exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), QuoteWebHandler)
    print(f"货拉拉报价网页已启动: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


class QuoteWebHandler(BaseHTTPRequestHandler):
    server_version = "HuolalaQuoteWeb/0.1"

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self._send_file(WEB_DIR / "index.html")
                return
            if parsed.path == "/api/defaults":
                self._send_json(defaults_payload())
                return
            if parsed.path.startswith("/api/jobs/"):
                job_id = parsed.path.removeprefix("/api/jobs/").strip("/")
                self._send_json(job_payload(job_id))
                return
            static_path = WEB_DIR / unquote(parsed.path.lstrip("/"))
            if static_path.is_file() and static_path.resolve().is_relative_to(WEB_DIR.resolve()):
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
            payload = self._read_json()
            if parsed.path == "/api/preview":
                self._send_json(preview_payload(payload))
                return
            if parsed.path == "/api/run":
                self._send_json(start_job(payload))
                return
            if parsed.path.startswith("/api/jobs/") and parsed.path.endswith("/cancel"):
                job_id = parsed.path.removeprefix("/api/jobs/").removesuffix("/cancel").strip("/")
                self._send_json(cancel_job(job_id))
                return
            self._send_error(HTTPStatus.NOT_FOUND, "未找到接口")
        except UserFacingError as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"接口异常: {exc}")

    def log_message(self, format: str, *args: Any) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] {format % args}")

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
        content = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", MIME_TYPES.get(path.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _send_error(self, status: HTTPStatus, message: str) -> None:
        self._send_json({"ok": False, "error": message}, status=status)


class UserFacingError(Exception):
    pass


def defaults_payload() -> dict[str, Any]:
    sample_dirs = [
        Path("D:/codex/auto_input2.0/input"),
        ROOT / "input",
    ]
    samples: list[str] = []
    for directory in sample_dirs:
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.xlsx")):
            samples.append(str(path))
    return {
        "ok": True,
        "rules": str(DEFAULT_RULES),
        "samples": samples[:20],
        "default_cdp_url": "http://127.0.0.1:9222",
        "strategies": [
            {"value": "only_blank", "label": "只补空白价格"},
            {"value": "all", "label": "全部重跑"},
            {"value": "failed", "label": "只重跑失败项"},
        ],
    }


def preview_payload(payload: dict[str, Any]) -> dict[str, Any]:
    excel = require_existing_excel(payload.get("excel"))
    sheet_name = clean_optional_text(payload.get("sheet"))
    rules_path = Path(clean_optional_text(payload.get("rules")) or DEFAULT_RULES)
    if not rules_path.exists():
        raise UserFacingError(f"车型规则不存在: {rules_path}")

    rules = load_vehicle_rules(rules_path)
    workbook = load_workbook(excel, data_only=False)
    sheet = workbook[sheet_name] if sheet_name else workbook.active
    field_map = identify_fields(sheet, rules)
    sample_rows = []
    for row_number in range(field_map.data_start_row, min(sheet.max_row, field_map.data_start_row + 4) + 1):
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
    }


def start_job(payload: dict[str, Any]) -> dict[str, Any]:
    active = STATE.active_job()
    if active:
        raise UserFacingError(f"已有任务正在运行: {active.id}")

    excel = require_existing_excel(payload.get("excel"))
    sheet = clean_optional_text(payload.get("sheet"))
    start_row = parse_int(payload.get("start_row"), 3, "起始行")
    rows = parse_int(payload.get("rows"), 10, "行数")
    strategy = clean_optional_text(payload.get("strategy")) or "only_blank"
    if strategy not in {"only_blank", "all", "failed"}:
        raise UserFacingError("复跑策略不正确")
    max_vehicles = parse_optional_int(payload.get("max_vehicles"), "车型数量")
    cdp_url = clean_optional_text(payload.get("cdp_url")) or None
    no_login_prompt = bool(payload.get("no_login_prompt", True))
    refresh_before_run = bool(payload.get("refresh_before_run", True))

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
    )
    STATE.add_job(job)
    thread = threading.Thread(target=run_job, args=(job,), daemon=True)
    thread.start()
    return {"ok": True, "job": public_job(job)}


def cancel_job(job_id: str) -> dict[str, Any]:
    job = STATE.get_job(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    if job.process and job.status == "running":
        job.process.terminate()
        job.status = "cancelled"
        job.finished_at = datetime.now().isoformat(timespec="seconds")
    return {"ok": True, "job": public_job(job)}


def run_job(job: WebJob) -> None:
    job.started_at = datetime.now().isoformat(timespec="seconds")
    try:
        if job.refresh_before_run and job.cdp_url:
            job.status = "refreshing"
            refresh_order_page(job.cdp_url)
        job.status = "running"
        command = [
            sys.executable,
            "-X",
            "utf8",
            "-u",
            "-m",
            "huolala_power.prototype_real_run",
            "--excel",
            job.excel,
            "--start-row",
            str(job.start_row),
            "--rows",
            str(job.rows),
            "--strategy",
            job.strategy,
        ]
        if job.sheet:
            command.extend(["--sheet", job.sheet])
        if job.max_vehicles is not None:
            command.extend(["--max-vehicles", str(job.max_vehicles)])
        if job.cdp_url:
            command.extend(["--cdp-url", job.cdp_url])
        if job.no_login_prompt:
            command.append("--no-login-prompt")

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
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

        job.result_excel = parse_result_path(Path(job.stdout_log), Path(job.stderr_log))
        if job.status != "cancelled":
            job.status = "succeeded" if job.return_code == 0 else "failed"
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
    finally:
        job.finished_at = datetime.now().isoformat(timespec="seconds")
        job.process = None


def refresh_order_page(cdp_url: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(cdp_url)
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            pages = list(context.pages)
            huolala_pages = [page for page in pages if "huolala.cn" in page.url]
            page = huolala_pages[-1] if huolala_pages else pages[-1] if pages else context.new_page()
            page.reload(wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
        finally:
            browser.close()


def job_payload(job_id: str) -> dict[str, Any]:
    job = STATE.get_job(job_id)
    if not job:
        raise UserFacingError("任务不存在")
    payload = public_job(job)
    payload["progress"] = parse_progress(Path(job.stderr_log), job.start_row, job.rows)
    payload["stdout_tail"] = read_tail(Path(job.stdout_log))
    payload["stderr_tail"] = read_tail(Path(job.stderr_log))
    return {"ok": True, "job": payload}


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
        "error": job.error,
        "return_code": job.return_code,
    }


def parse_progress(log_path: Path, start_row: int, rows: int) -> dict[str, Any]:
    text = read_text_if_exists(log_path)
    saved_rows = [int(item) for item in re.findall(r"行\s+(\d+)\s+已保存", text)]
    started_rows = [int(item) for item in re.findall(r"开始处理行\s+(\d+)", text)]
    quote_count = len(re.findall(r"quote_read", text))
    failed_rows = len(re.findall(r"row_failed|地址或报价流程失败", text))
    current_row = started_rows[-1] if started_rows else None
    done_count = len(set(saved_rows))
    return {
        "start_row": start_row,
        "rows": rows,
        "current_row": current_row,
        "saved_rows": done_count,
        "quote_count": quote_count,
        "failed_rows": failed_rows,
        "percent": round(min(100, 100 * done_count / max(rows, 1)), 1),
    }


def parse_result_path(stdout_log: Path, stderr_log: Path) -> str:
    text = read_text_if_exists(stdout_log) + "\n" + read_text_if_exists(stderr_log)
    matches = re.findall(r"(?:结果文件|运行结束):\s*(.+?\.xlsx)", text)
    return matches[-1].strip() if matches else ""


def read_tail(path: Path, limit: int = 6000) -> str:
    if not path.exists():
        return ""
    data = path.read_text(encoding="utf-8", errors="replace")
    return data[-limit:]


def read_text_if_exists(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def field_map_payload(field_map) -> dict[str, Any]:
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


def require_existing_excel(value: object) -> Path:
    text = clean_optional_text(value)
    if not text:
        raise UserFacingError("请填写 Excel 路径")
    path = Path(text)
    if not path.exists():
        raise UserFacingError(f"Excel 不存在: {path}")
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise UserFacingError("只支持 .xlsx 或 .xlsm")
    return path


def clean_optional_text(value: object) -> str:
    return str(value or "").strip().strip('"')


def parse_int(value: object, default: int, label: str) -> int:
    text = clean_optional_text(value)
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
    text = clean_optional_text(value)
    if not text:
        return None
    return parse_int(text, 0, label)


if __name__ == "__main__":
    raise SystemExit(main())
