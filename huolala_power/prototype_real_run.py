from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .address_match import address_similarity
from .browser import HuolalaBrowser
from .excel_io import (
    RED_FILL,
    YELLOW_FILL,
    append_address_mismatch,
    iter_target_rows,
    mark_row,
    prepare_output_workbook,
    row_values,
    should_process_cell,
    timestamped_output_path,
)
from .models import RunArtifacts
from .rules import load_vehicle_rules
from .run_log import JsonlLogger, configure_text_logger
from .text_utils import normalize_text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="货拉拉真实网页报价原型验证脚本")
    parser.add_argument("--excel", required=True, help="输入 Excel 文件")
    parser.add_argument("--sheet", default=None, help="工作表名称；默认使用活动工作表")
    parser.add_argument("--rules", default="config/vehicle_rules.csv", help="车型规则 CSV")
    parser.add_argument("--start-row", type=int, default=3, help="起始数据行")
    parser.add_argument("--rows", type=int, default=10, help="处理行数")
    parser.add_argument("--strategy", choices=("only_blank", "all", "failed"), default="only_blank")
    parser.add_argument("--max-vehicles", type=int, default=None, help="每行最多处理几个匹配车型")
    parser.add_argument("--user-data-dir", default=str(Path.home() / ".huolala_power" / "browser_profile"))
    parser.add_argument("--cdp-url", default=None, help="连接已启动的 Edge remote debugging 地址，例如 http://127.0.0.1:9222")
    parser.add_argument("--ready-timeout", type=int, default=300, help="等待同城下单页左侧发/收地址栏出现的秒数")
    parser.add_argument("--keep-open", dest="keep_open", action="store_true", default=True)
    parser.add_argument("--close-browser", dest="keep_open", action="store_false")
    parser.add_argument("--no-login-prompt", action="store_true", help="跳过人工登录确认提示")
    return parser


def create_artifacts(excel_path: Path) -> RunArtifacts:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = Path("logs")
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
        browser.wait_for_login_confirmation(skip_prompt=args.no_login_prompt)
        browser.wait_until_order_page_ready(timeout_seconds=args.ready_timeout)

        for row_number in iter_target_rows(args.start_row, args.rows, sheet.max_row):
            values = row_values(sheet, row_number, field_map)
            supplier = values["supplier"]
            from_address = values["from_address"]
            to_address = values["to_address"]
            logger.info("开始处理行 %s 供应商=%s", row_number, supplier)
            jsonl.write("row_started", row_number=row_number, supplier=supplier)

            try:
                if from_address != last_from_address:
                    logger.info("发货城市由网页根据发货地址自动识别，跳过发货城市下拉选择")
                    jsonl.write("departure_city_auto_detected", row_number=row_number, from_address=from_address)
                    last_from_result = browser.fill_address("from", from_address)
                    last_from_address = from_address
                else:
                    logger.info("发货地址未变化，复用上一行网页地址")

                if to_address != last_to_address:
                    last_to_result = browser.fill_address("to", to_address)
                    last_to_address = to_address
                else:
                    logger.info("到货地址未变化，复用上一行网页地址")

                if not last_from_result or not last_to_result:
                    raise RuntimeError("地址填写结果为空")
                if last_from_result.severity != "ok" or last_to_result.severity != "ok":
                    raise RuntimeError(f"地址推荐未通过自动选择阈值: 发={last_from_result.reason}; 收={last_to_result.reason}")

                address_warning = _check_address_consistency(
                    workbook,
                    sheet,
                    field_map,
                    row_number,
                    supplier,
                    from_address,
                    to_address,
                    last_from_result.final,
                    last_to_result.final,
                )
                if address_warning:
                    sheet.cell(row=row_number, column=field_map.address_error_col, value=address_warning)
                    mark_row(sheet, row_number, field_map, YELLOW_FILL)

                distance_written = False
                for vehicle in vehicles:
                    target_cell = sheet.cell(row=row_number, column=vehicle.column_index)
                    if not should_process_cell(target_cell.value, strategy):
                        continue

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
                        target_cell.fill = RED_FILL
                        continue

                    target_cell.value = quote.price
                    if not distance_written and (strategy == "all" or not sheet.cell(row=row_number, column=field_map.distance_col).value):
                        sheet.cell(row=row_number, column=field_map.distance_col, value=quote.distance)
                        distance_written = True
                    if vehicle_warning:
                        existing = sheet.cell(row=row_number, column=field_map.address_error_col).value or ""
                        sheet.cell(
                            row=row_number,
                            column=field_map.address_error_col,
                            value=(existing + "；" if existing else "") + vehicle_warning,
                        )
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
                sheet.cell(row=row_number, column=field_map.address_error_col, value=reason[:250])
                mark_row(sheet, row_number, field_map, RED_FILL)
                jsonl.write("row_failed", row_number=row_number, supplier=supplier, error=reason)
            finally:
                workbook.save(artifacts.output_excel)
                logger.info("行 %s 已保存", row_number)

    logger.info("运行结束: %s", artifacts.output_excel)
    print(f"结果文件: {artifacts.output_excel}")
    print(f"日志文件: {artifacts.text_log}")
    print(f"JSONL日志: {artifacts.jsonl_log}")
    return 0


def _check_address_consistency(
    workbook,
    sheet,
    field_map,
    row_number: int,
    supplier: str,
    excel_from: str,
    excel_to: str,
    web_from: str,
    web_to: str,
) -> str:
    from_score = address_similarity(excel_from, web_from).score
    to_score = address_similarity(excel_to, web_to).score
    from_match = normalize_text(excel_from) == normalize_text(web_from)
    to_match = normalize_text(excel_to) == normalize_text(web_to)
    if from_match and to_match:
        return ""

    result = "地址不一致 / 黄色嫌疑"
    advice = "请人工核对网页最终参与计价地址"
    append_address_mismatch(
        workbook,
        row_number,
        supplier,
        excel_from,
        web_from,
        from_score,
        excel_to,
        web_to,
        to_score,
        result,
        advice,
    )
    return f"{result}: 发货相似度 {from_score:.2f}, 到货相似度 {to_score:.2f}"


if __name__ == "__main__":
    raise SystemExit(main())
