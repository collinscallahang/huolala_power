from __future__ import annotations

import unittest

from huolala_power.web_server import parse_progress, parse_result_path, read_text


class FakeLogPath:
    def __init__(self, data: bytes = b"") -> None:
        self.data = data

    def exists(self) -> bool:
        return True

    def read_bytes(self) -> bytes:
        return self.data


class WebServerStatusTests(unittest.TestCase):
    def test_read_text_decodes_gbk_worker_stderr(self) -> None:
        stderr_log = FakeLogPath("2026 [INFO] 输出 Excel: D:\\结果文件.xlsx\n".encode("gbk"))
        stdout_log = FakeLogPath()

        self.assertIn("输出 Excel", read_text(stderr_log))  # type: ignore[arg-type]
        self.assertEqual(parse_result_path(stdout_log, stderr_log), "D:\\结果文件.xlsx")  # type: ignore[arg-type]

    def test_parse_progress_uses_current_row_for_live_percent(self) -> None:
        log_path = FakeLogPath(
            "\n".join(
                [
                    "2026 [INFO] 开始处理行 3 供应商=测试供应商",
                    "2026 [INFO] 行 3 车型 厢式货车&飞翼车 9.6 开始报价",
                    "2026 [INFO] quote_read distance=150.0 price=1408.77",
                ]
            )
            .encode("utf-8")
        )

        progress = parse_progress(log_path, start_row=3, rows=35)  # type: ignore[arg-type]

        self.assertEqual(progress["current_row"], 3)
        self.assertEqual(progress["current_row_index"], 1)
        self.assertEqual(progress["saved_rows"], 0)
        self.assertEqual(progress["quote_count"], 1)
        self.assertGreater(progress["percent"], 0)


if __name__ == "__main__":
    unittest.main()
