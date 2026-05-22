from __future__ import annotations

import argparse
import os
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .address_match import address_similarity
from .browser import HuolalaBrowser
from .excel_io import (
    iter_target_rows,
    prepare_output_workbook,
    row_values,
    should_process_cell,
    timestamped_output_path,
)
from .models import RunArtifacts
from .rules import load_vehicle_rules
from .run_log import JsonlLogger, configure_text_logger


ADDRESS_ANALYSIS_THRESHOLD = 0.8
ROOT = Path(os.environ.get("HUOLALA_POWER_DATA_DIR") or Path(__file__).resolve().parents[1])
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
DEFAULT_RULES = ROOT / "config" / "vehicle_rules.csv"
if not DEFAULT_RULES.exists():
    DEFAULT_RULES = BUNDLE_ROOT / "config" / "vehicle_rules.csv"
DEFAULT_USER_DATA_DIR = ROOT / ".runtime" / "browser_profile"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="货拉拉真实网页报价原型验证脚本")
    parser.add_argument("--excel", required=True, help="输入 Excel 文件")
    parser.add_argument("--sheet", default=None, help="工作表名称；默认使用活动工作表")
    parser.add_argument("--rules", default=str(DEFAULT_RULES), help="车型规则 CSV")
    parser.add_argument("--start-row", type=int, default=3, help="起始数据行")
    parser.add_argument("--rows", type=int, default=10, help="处理行数")
    parser.add_argument("--strategy", choices=("only_blank", "all", "failed"), default="only_blank")
    parser.add_argument("--max-vehicles", type=int, default=None, help="每行最多处理几个匹配车型")
    parser.add_argument("--user-data-dir", default=str(DEFAULT_USER_DATA_DIR))
    parser.add_argument("--cdp-url", default=None, help="连接已启动的 Edge remote debugging 地址，例如 http://127.0.0.1:9222")
    parser.add_argument("--ready-timeout", type=int, default=300, help="等待同城下单页左侧发/收地址栏出现的秒数")
    parser.add_argument("--login-confirm-file", default=None, help="网页端确认登录的信号文件")
    parser.add_argument("--keep-open", dest="keep_open", action="store_true", default=True)
    parser.add_argument("--close-browser", dest="keep_open", action="store_false")
    parser.add_argument("--no-login-prompt", action="store_true", help="跳过人工登录确认提示")
    return parser


def create_artifacts(excel_path: Path) -> RunArtifacts:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = ROOT / "logs"
    return RunArtifacts(
        output_excel=timestamped_output_path(excel_path),
        text_log=log_dir / f"prototype_real_run_{stamp}.log",
        jsonl_log=log_dir / f"prototype_real_run_{stamp}.jsonl",
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    excel_path = Path(args.excel)
    artifacts = create_artifacts(excel_path)
    logger = configure_text_logger(artifacts.text_log)
    jsonl = JsonlLogger(artifacts.jsonl_log)

    rules = load_vehicle_rules(args.rules)
    workbook, sheet, field_map = prepare_output_workbook(excel_path, args.sheet, rules)
    if field_map.address_error_col is None:
        raise RuntimeError("未能创建地址错误分析列")
    address_error_col = field_map.address_error_col
    workbook.save(artifacts.output_excel)

    logger.info("输出 Excel: %s", artifacts.output_excel)
    logger.info("字段识别: %s", field_map)
    jsonl.write("field_map", field_map=asdict(field_map))

    last_from_address = None
    last_to_address = None
    last_from_result = None
    last_to_result = None

    strategy = "only_blank" if args.strategy == "only_blank" else args.strategy
    vehicles = field_map.vehicle_columns
    if args.max_vehicles is not None:
        vehicles = vehicles[: args.max_vehicles]

    with HuolalaBrowser(
        user_data_dir=Path(args.user_data_dir),
        cdp_url=args.cdp_url,
        keep_open=args.keep_open,
        logger=logger,
        jsonl=jsonl,
    ) as browser:
        confirm_file = Path(args.login_confirm_file) if args.login_confirm_file else None
        browser.wait_for_login_confirmation(skip_prompt=args.no_login_prompt, confirm_file=confirm_file)
        browser.wait_until_order_page_ready(timeout_seconds=args.ready_timeout)
        browser.reset_route_addresses()

        for row_number in iter_target_rows(args.start_row, args.rows, sheet.max_row):
            values = row_values(sheet, row_number, field_map)
            supplier = values["supplier"]
            from_address = values["from_address"]
            to_address = values["to_address"]
            sheet.cell(row=row_number, column=address_error_col, value=None)
            logger.info("开始处理行 %s 供应商=%s", row_number, supplier)
            jsonl.write("row_started", row_number=row_number, supplier=supplier)
            pending_vehicles = [
                vehicle
                for vehicle in vehicles
                if should_process_cell(sheet.cell(row=row_number, column=vehicle.column_index).value, strategy)
            ]

            if not pending_vehicles:
                logger.info("行 %s 当前策略=%s，无待报价车型，跳过地址填写和车型选择", row_number, strategy)
                jsonl.write("row_skipped_no_pending_vehicle", row_number=row_number, supplier=supplier, strategy=strategy)
                workbook.save(artifacts.output_excel)
                logger.info("行 %s 已保存", row_number)
                continue

            try:
                if from_address != last_from_address or last_from_result is None:
                    logger.info("发货城市由网页根据发货地址自动识别，跳过发货城市下拉选择")
                    jsonl.write("departure_city_auto_detected", row_number=row_number, from_address=from_address)
                    last_from_result = browser.fill_address("from", from_address, hint=supplier)
                    if last_from_result.severity == "failed":
                        raise RuntimeError(_address_failure_analysis("发货地址", last_from_result))
                    last_from_address = from_address
                    logger.info("发货地址已选择，继续填写收货地址")
                else:
                    logger.info("发货地址未变化，复用上一行已选地址")

                if to_address != last_to_address or last_to_result is None:
                    last_to_result = browser.fill_address("to", to_address)
                    if last_to_result.severity == "failed":
                        raise RuntimeError(_address_failure_analysis("收货地址", last_to_result))
                    last_to_address = to_address
                    logger.info("收货地址已选择，继续报价")
                else:
                    logger.info("收货地址未变化，复用上一行已选地址")

                if not last_from_result or not last_to_result:
                    raise RuntimeError("地址填写结果为空")

                address_warning = _check_address_consistency(
                    from_address,
                    to_address,
                    last_from_result.final,
                    last_to_result.final,
                )
                if address_warning:
                    _append_error_analysis(sheet, row_number, address_error_col, address_warning)

                distance_written = False
                for vehicle in pending_vehicles:
                    target_cell = sheet.cell(row=row_number, column=vehicle.column_index)
                    logger.info("行 %s 车型 %s 开始报价", row_number, vehicle.header)
                    quote = None
                    last_error = ""
                    vehicle_warning = ""
                    for attempt in range(1, 3):
                        try:
                            selection = browser.select_vehicle(vehicle.rule.web_length, vehicle.rule.web_requirements)
                            vehicle_warning = selection.get("warning", "")
                            quote = browser.read_quote()
                            break
                        except Exception as exc:
                            last_error = str(exc)
                            logger.exception("行 %s 车型 %s 第 %s 次失败", row_number, vehicle.header, attempt)
                            jsonl.write(
                                "vehicle_attempt_failed",
                                row_number=row_number,
                                vehicle=vehicle.header,
                                attempt=attempt,
                                error=last_error,
                            )

                    if quote is None:
                        target_cell.value = f"失败: {last_error[:120]}"
                        _append_error_analysis(
                            sheet,
                            row_number,
                            address_error_col,
                            f"车型 {vehicle.header} 报价失败: {last_error[:180]}",
                        )
                        continue

                    target_cell.value = quote.price
                    logger.info(
                        "报价成功：行 %s，车型=%s，总里程=%s，运费一口价=%s",
                        row_number,
                        vehicle.header,
                        quote.distance,
                        quote.price,
                    )
                    if not distance_written and (strategy == "all" or not sheet.cell(row=row_number, column=field_map.distance_col).value):
                        sheet.cell(row=row_number, column=field_map.distance_col, value=quote.distance)
                        distance_written = True
                    if vehicle_warning:
                        _append_error_analysis(sheet, row_number, address_error_col, vehicle_warning)
                    jsonl.write(
                        "vehicle_succeeded",
                        row_number=row_number,
                        supplier=supplier,
                        vehicle=vehicle.header,
                        web_length=vehicle.rule.web_length,
                        web_requirements=list(vehicle.rule.web_requirements),
                        price=quote.price,
                        distance=quote.distance,
                    )

            except Exception as exc:
                reason = str(exc)
                logger.exception("行 %s 地址或报价流程失败", row_number)
                sheet.cell(row=row_number, column=address_error_col, value=reason[:1000])
                for vehicle in vehicles:
                    target_cell = sheet.cell(row=row_number, column=vehicle.column_index)
                    if should_process_cell(target_cell.value, strategy):
                        target_cell.value = f"失败: {reason[:120]}"
                jsonl.write("row_failed", row_number=row_number, supplier=supplier, error=reason)
            finally:
                workbook.save(artifacts.output_excel)
                logger.info("行 %s 已保存", row_number)

    logger.info("运行结束: %s", artifacts.output_excel)
    print(f"结果文件: {artifacts.output_excel}")
    print(f"日志文件: {artifacts.text_log}")
    print(f"JSONL日志: {artifacts.jsonl_log}")
    return 0


def _append_error_analysis(sheet, row_number: int, column: int, message: str) -> None:
    message = str(message or "").strip()
    if not message:
        return
    cell = sheet.cell(row=row_number, column=column)
    existing = str(cell.value).strip() if cell.value else ""
    cell.value = f"{existing}；{message}" if existing else message


def _short_text(value: object, limit: int = 90) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _format_candidate(candidate: dict[str, object], index: int) -> str:
    text = _short_text(candidate.get("candidate") or candidate.get("text") or "", 70)
    score = candidate.get("score")
    score_part = f"相似度 {score:.2f}" if isinstance(score, (int, float)) else ""
    reason = str(candidate.get("reason") or "").strip()
    allowed = candidate.get("auto_select_allowed")
    allowed_part = "可自动选" if allowed is True else "不可自动选" if allowed is False else ""
    detail = "，".join(part for part in (score_part, allowed_part, reason) if part)
    return f"{index}. {text}" + (f"（{detail}）" if detail else "")


def _address_failure_analysis(label: str, result) -> str:
    reason_text = str(result.reason or "")
    parts = [
        f"原因: {reason_text}",
        f"原始地址: {_short_text(result.original, 120)}",
        f"网页最终地址: {_short_text(result.final or '空', 120)}",
        f"最终相似度: {result.score:.2f}",
    ]
    if result.selected:
        parts.append(f"已尝试候选: {_short_text(result.selected, 120)}")

    candidates = list(result.candidates or [])[:3]
    if candidates:
        parts.append("候选分析: " + "；".join(_format_candidate(item, index) for index, item in enumerate(candidates, 1)))
    else:
        parts.append("候选分析: 未读取到可点击候选项，可能是网页未返回推荐结果、候选下拉未被脚本识别，或输入框文本尚未被网页确认")

    if "下拉列表仍未收起" in reason_text:
        parts.append("判断: 下拉仍展开，脚本无法确认网页已真实选中候选地址；为避免用输入框临时文本报价，已中止本行")
    elif "未点击候选地址" in reason_text:
        parts.append("判断: 没有发生候选点击确认，当前规则不把输入框临时文本当作有效报价地址")
    elif "没有推荐结果" in reason_text:
        parts.append("判断: 货拉拉没有返回可选地址，需要人工换关键词或确认该地址")

    return f"{label}未完成选择。分析：" + "；".join(parts)


def _low_similarity_message(label: str, excel_value: str, web_value: str, score) -> str:
    reason = score.reason or "相似度低于 0.8，需要人工核对网页最终参与计价地址"
    if not score.auto_select_allowed and score.reason:
        reason = f"{reason}；推荐地址未满足自动选择约束"
    return (
        f"{label}相似度 {score.score:.2f} < {ADDRESS_ANALYSIS_THRESHOLD:.2f}，需人工核对；"
        f"Excel: {_short_text(excel_value, 100)}；网页: {_short_text(web_value, 100)}；原因: {reason}"
    )


def _check_address_consistency(
    excel_from: str,
    excel_to: str,
    web_from: str,
    web_to: str,
) -> str:
    from_score = address_similarity(excel_from, web_from)
    to_score = address_similarity(excel_to, web_to)
    messages: list[str] = []
    if from_score.score < ADDRESS_ANALYSIS_THRESHOLD:
        messages.append(_low_similarity_message("发货地址", excel_from, web_from, from_score))
    if to_score.score < ADDRESS_ANALYSIS_THRESHOLD:
        messages.append(_low_similarity_message("收货地址", excel_to, web_to, to_score))
    return "；".join(messages)


if __name__ == "__main__":
    raise SystemExit(main())
