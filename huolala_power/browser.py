from __future__ import annotations

import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .address_match import address_similarity, choose_best_address
from .parsers import parse_fixed_price, parse_total_distance


HUOLALA_URL = "https://bfe-epc-web-v.huolala.cn/#/order-center/same-city?from=menu"
HUOLALA_ORIGIN = "https://bfe-epc-web-v.huolala.cn"
ROOT = Path(os.environ.get("HUOLALA_POWER_DATA_DIR") or Path(__file__).resolve().parents[1])
EDGE_PATHS = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)
REQUIREMENT_ALIASES = {
    "厢式货车": ("厢式货车",),
    "飞翼车": ("飞翼车",),
    "平板车": ("平板货车", "平板车"),
    "高栏车": ("高栏货车", "高栏车"),
    "带尾板": ("带尾板",),
    "开顶": ("开顶",),
    "侧板可拆": ("侧板可拆",),
    "立柱可拆": ("立柱可拆",),
    "随车吊": ("随车吊",),
    "自卸车": ("自卸车",),
    "新能源": ("新能源",),
    "篷布": ("篷布",),
    "枕木": ("枕木",),
    "需棉被": ("需棉被",),
}
COMMON_REQUIREMENTS = tuple(REQUIREMENT_ALIASES)


@dataclass
class AddressFillResult:
    original: str
    final: str
    selected: str
    score: float
    severity: str
    reason: str
    candidates: list[dict[str, Any]]


@dataclass
class QuoteSnapshot:
    distance: float
    price: float
    raw_distance_text: str
    raw_price_text: str
    service: str = ""


class HuolalaBrowser:
    def __init__(
        self,
        *,
        edge_path: Path | None = None,
        user_data_dir: Path | None = None,
        cdp_url: str | None = None,
        keep_open: bool = True,
        logger=None,
        jsonl=None,
    ):
        self.edge_path = edge_path or find_edge_path()
        self.user_data_dir = user_data_dir or ROOT / ".runtime" / "browser_profile"
        self.cdp_url = cdp_url
        self.keep_open = keep_open
        self.logger = logger
        self.jsonl = jsonl
        self._playwright = None
        self.browser = None
        self.context = None
        self.page = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.keep_open:
            self.close()

    def start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("缺少 playwright，请先安装 requirements.txt") from exc

        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._playwright = sync_playwright().start()
        except PermissionError as exc:
            raise RuntimeError("浏览器启动被 Windows 拒绝访问，请关闭旧服务后重新启动工具。") from exc
        if self.cdp_url:
            try:
                self.browser = self._playwright.chromium.connect_over_cdp(self.cdp_url, timeout=10000)
            except Exception as exc:
                raise RuntimeError(f"连接浏览器调试端口失败，请确认 {self.cdp_url} 已启动且可访问") from exc
            self.context = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context(viewport=None)
            self._prepare_browser_context()
            self.page = self._select_single_order_page()
            self._open_order_page()
        else:
            self.context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.user_data_dir),
                executable_path=str(self.edge_path),
                headless=False,
                viewport=None,
                args=[
                    "--start-maximized",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-notifications",
                ],
            )
            self._prepare_browser_context()
            self.page = self._select_single_order_page()
            self._open_order_page()
        self.page.bring_to_front()
        self._log("browser_started", url=self.page.url, edge_path=str(self.edge_path), cdp_url=self.cdp_url)

    def _prepare_browser_context(self) -> None:
        try:
            self.context.grant_permissions(["geolocation", "notifications"], origin=HUOLALA_ORIGIN)
            self.context.set_geolocation({"latitude": 31.8206, "longitude": 117.2272})
            self._log("browser_permissions_prepared", origin=HUOLALA_ORIGIN)
        except Exception as exc:
            self._log("browser_permissions_prepare_failed", error=str(exc))

    def close(self) -> None:
        if self.cdp_url:
            # CDP mode is used for a user-owned visible browser. Leave it open.
            if self._playwright:
                self._playwright.stop()
            return
        if self.context:
            self.context.close()
        if self._playwright:
            self._playwright.stop()

    def _select_single_order_page(self):
        pages = list(self.context.pages)
        huolala_pages = [page for page in pages if "huolala.cn" in page.url]
        same_city_pages = [page for page in huolala_pages if "same-city" in page.url]
        page = same_city_pages[0] if same_city_pages else huolala_pages[0] if huolala_pages else pages[0] if pages else None
        if page is None:
            page = self.context.new_page()

        closed = []
        for extra in huolala_pages:
            if extra == page:
                continue
            try:
                closed.append(extra.url)
                extra.close()
            except Exception as exc:
                self._log("extra_order_page_close_failed", url=extra.url, error=str(exc))
        if closed:
            self._log("extra_order_pages_closed", count=len(closed), urls=closed)
        return page

    def wait_for_login_confirmation(self, skip_prompt: bool = False, confirm_file: Path | None = None) -> None:
        if skip_prompt:
            return
        if confirm_file is not None:
            confirm_file.parent.mkdir(parents=True, exist_ok=True)
            self._log("login_waiting_for_web_confirmation", confirm_file=str(confirm_file))
            while not confirm_file.exists():
                self.page.wait_for_timeout(1000)
            self._log("login_confirmed_by_web", confirm_file=str(confirm_file))
            return
        print("请在打开的 Edge 中人工登录货拉拉，并确认停留在企业版同城下单页。完成后回到这里按 Enter 继续。")
        input()

    def wait_until_order_page_ready(self, timeout_seconds: int = 300) -> None:
        deadline = time.time() + timeout_seconds
        last_url = ""
        while time.time() < deadline:
            try:
                last_url = self.page.url
                candidates = self._address_input_candidates()
                if len(candidates) >= 2:
                    self._log("order_page_ready", url=last_url, address_input_candidates=candidates)
                    return
                body = self.page.locator("body").inner_text(timeout=3000)
                if "货运路线" in body and ("发" in body or "收" in body):
                    self.page.wait_for_timeout(1000)
                    candidates = self._address_input_candidates()
                    if len(candidates) >= 2:
                        self._log("order_page_ready", url=last_url, address_input_candidates=candidates)
                        return
            except Exception as exc:
                self._log("order_page_wait_retry", error=str(exc), url=last_url)
            self.page.wait_for_timeout(2000)
        raise RuntimeError(f"等待同城下单页超时，仍未找到左侧发/收地址栏，当前 URL: {last_url}")

    def reset_route_addresses(self) -> None:
        self._clear_route_address_inputs()

    def _open_order_page(self) -> None:
        current_url = self.page.url or ""
        if "huolala.cn" in current_url and "same-city" in current_url:
            self._log("order_page_reused", url=current_url)
            self.page.wait_for_timeout(1000)
            return

        self._log("order_page_navigate", from_url=current_url, to_url=HUOLALA_URL)
        self.page.goto(HUOLALA_URL, wait_until="domcontentloaded", timeout=60000)
        self.page.wait_for_timeout(1500)

    def select_departure_city(self, city: str) -> None:
        city = city.strip()
        if not city:
            return
        city_short = city[:-1] if city.endswith("市") else city
        current = self.page.evaluate(
            """
            () => {
              const input = document.querySelector('#city');
              let node = input;
              for (let i = 0; i < 5 && node; i += 1, node = node.parentElement) {
                const text = (node.innerText || node.textContent || '').replace(/\\s+/g, '').trim();
                if (text) return text;
              }
              return '';
            }
            """
        )
        if city_short and city_short in current:
            self._log("departure_city_already_selected", city=city, current=current)
            return

        city_input = self.page.locator("#city")
        self._wait_for_page_unblocked()
        city_input.click(timeout=8000, force=True)
        city_input.press("Control+A", timeout=3000)
        city_input.press("Backspace", timeout=3000)
        self.page.keyboard.type(city_short, delay=20)
        self.page.wait_for_timeout(800)
        clicked = self.page.evaluate(
            """
            (cityShort) => {
              const nodes = Array.from(document.querySelectorAll('.ant-select-item-option, [role="option"], .ant-select-dropdown div'));
              for (const node of nodes) {
                const rect = node.getBoundingClientRect();
                const style = window.getComputedStyle(node);
                const text = (node.innerText || node.textContent || '').replace(/\\s+/g, '').trim();
                if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') continue;
                if (text === cityShort || text.includes(cityShort)) {
                  node.click();
                  return text;
                }
              }
              return '';
            }
            """,
            city_short,
        )
        if not clicked:
            self.page.get_by_text(city_short, exact=False).first.click(timeout=5000)
            clicked = city_short
        self.page.wait_for_timeout(1200)
        self._log("departure_city_selected", city=city, selected=clicked)

    def fill_address(self, kind: str, address: str, *, hint: str = "") -> AddressFillResult:
        if kind not in {"from", "to"}:
            raise ValueError("kind must be 'from' or 'to'")

        try:
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(250)
        except Exception:
            pass
        locator = self._route_address_input(kind)
        self._wait_for_page_unblocked()
        self._fill_locator(locator, address)
        self.page.wait_for_timeout(1200)

        candidate_items = self._read_candidates_after_fill(kind, address, locator)
        candidates = [item["text"] for item in candidate_items]
        selection = choose_best_address(address, candidates, hint=hint)
        if selection.selected:
            item = self._find_candidate_item(candidate_items, selection.selected.candidate)
            if item:
                self._click_candidate_item(item)
            else:
                self._click_candidate(selection.selected.candidate)
            confirmed = self._confirm_candidate_selection(kind, address, selection.selected.candidate)
            if not confirmed:
                self._log(
                    "address_candidate_click_retry",
                    kind=kind,
                    selected=selection.selected.candidate,
                    reason="first_click_not_confirmed",
                )
                candidate_items = self.read_address_candidate_items(kind, timeout_seconds=3)
                item = self._find_candidate_item(candidate_items, selection.selected.candidate)
                if item:
                    self._click_candidate_item(item)
                else:
                    self._click_candidate(selection.selected.candidate)
                self._confirm_candidate_selection(kind, address, selection.selected.candidate)

        final = self._read_final_route_address(kind)
        final_score = address_similarity(address, final) if final else None
        score = final_score.score if final_score else 0.0
        dropdown_still_open = self._address_dropdown_visible(kind)
        severity = selection.severity
        reason = selection.reason
        if selection.selected and not final:
            severity = "failed"
            reason = "已点击候选地址，但网页未确认选中"
        elif selection.selected and dropdown_still_open:
            severity = "failed"
            reason = "已点击候选地址，但下拉列表仍未收起，网页未真实选中"
        elif selection.selected and final:
            score_after_click = address_similarity(selection.selected.candidate, final).score
            original_after_click = address_similarity(address, final)
            if score_after_click < 0.8:
                severity = "suspect"
                reason = f"点击候选后网页最终地址与候选项相似度偏低 {score_after_click:.2f}"
            elif original_after_click.score < 0.8 or not original_after_click.auto_select_allowed:
                severity = "suspect"
                reason = f"已选择最符合候选地址；网页最终地址相似度 {original_after_click.score:.2f}: {original_after_click.reason}"
        elif dropdown_still_open:
            severity = "failed"
            reason = "未从候选地址中完成选择，下拉列表仍未收起"
        elif not selection.selected:
            severity = "failed"
            reason = "未点击候选地址，网页地址不能视为已确认"
        result = AddressFillResult(
            original=address,
            final=final,
            selected=selection.selected.candidate if selection.selected else "",
            score=score,
            severity=severity,
            reason=reason,
            candidates=[asdict(item) for item in selection.candidates],
        )
        self._log(
            "address_filled",
            kind=kind,
            original=address,
            final=final,
            selected=result.selected,
            score=score,
            severity=severity,
            reason=reason,
            candidates=result.candidates,
            dropdown_still_open=dropdown_still_open,
        )
        return result

    def _clear_route_address_inputs(self) -> None:
        for _ in range(5):
            if len(self._address_input_candidates()) >= 2:
                break
            self.page.wait_for_timeout(1000)

        try:
            self.page.keyboard.press("Escape")
        except Exception:
            pass

        cleared = []
        for kind in ("from", "to"):
            try:
                locator = self._route_address_input(kind)
                self._set_locator_value(locator, "")
                locator.click(timeout=5000, force=True)
                locator.press("Control+A", timeout=3000)
                locator.press("Backspace", timeout=3000)
                try:
                    locator.fill("", timeout=3000, force=True)
                except Exception:
                    self._set_locator_value(locator, "")
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(300)
                cleared.append(kind)
            except Exception as exc:
                self._log("route_address_clear_failed", kind=kind, error=str(exc))
        self.page.wait_for_timeout(800)
        if self._route_address_inputs_dirty():
            self._log("route_address_clear_still_dirty", reason="清空后仍有地址值或下拉残留，跳过整页刷新")
            for kind in ("from", "to"):
                try:
                    locator = self._route_address_input(kind)
                    self._set_locator_value(locator, "")
                    locator.press("Control+A", timeout=3000)
                    locator.press("Backspace", timeout=3000)
                    self.page.keyboard.press("Escape")
                except Exception as exc:
                    self._log("route_address_second_clear_failed", kind=kind, error=str(exc))
            self.page.wait_for_timeout(700)
        self._log("route_address_inputs_cleared", kinds=cleared)

    def _settle_after_address_fill(self) -> None:
        self._wait_for_page_unblocked(timeout_seconds=8)
        try:
            self.page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        self.page.wait_for_timeout(700)

    def _confirm_candidate_selection(self, kind: str, original: str, selected_candidate: str) -> bool:
        enter_sent = False
        tab_sent = False
        for _ in range(12):
            self._settle_after_address_fill()
            final = self._read_final_route_address(kind)
            original_score = address_similarity(original, final) if final else None
            selected_score = address_similarity(selected_candidate, final) if final else None
            final_ok = bool(
                final
                and selected_score
                and selected_score.score >= 0.8
            )
            dropdown_open = self._address_dropdown_visible(kind)
            self._log(
                "address_candidate_confirm_probe",
                kind=kind,
                final=final,
                final_ok=final_ok,
                dropdown_open=dropdown_open,
                original_score=original_score.score if original_score else 0.0,
                selected_score=selected_score.score if selected_score else 0.0,
            )
            if final_ok and not dropdown_open:
                return True
            if final_ok and dropdown_open:
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(300)
                if not self._address_dropdown_visible(kind):
                    return True
                self.page.keyboard.press("Tab")
                self.page.wait_for_timeout(300)
                if not self._address_dropdown_visible(kind):
                    return True
            elif not enter_sent:
                self.page.keyboard.press("Enter")
                enter_sent = True
                self.page.wait_for_timeout(500)
            elif not tab_sent:
                self.page.keyboard.press("Tab")
                tab_sent = True
                self.page.wait_for_timeout(500)
            else:
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(400)
        return False

    def _wait_for_page_unblocked(self, timeout_seconds: int = 15) -> None:
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            try:
                blocked = self.page.evaluate(
                    """
                    () => {
                      const blockers = Array.from(document.querySelectorAll('.ant-spin-blur, .ant-message-notice-content'));
                      return blockers.some((el) => {
                        const rect = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
                      });
                    }
                    """
                )
                if not blocked:
                    return
            except Exception:
                return
            self.page.wait_for_timeout(300)

    def _fill_locator(self, locator, value: str, delay: int = 15) -> None:
        try:
            self._set_locator_value(locator, "")
            locator.click(timeout=5000, force=True)
            locator.press("Control+A", timeout=3000)
            locator.press("Backspace", timeout=3000)
            try:
                if locator.input_value(timeout=1000).strip():
                    locator.fill("", timeout=3000, force=True)
            except Exception:
                self._set_locator_value(locator, "")
            self.page.keyboard.type(value, delay=delay)
            return
        except Exception as exc:
            self._log("locator_type_fallback", error=str(exc), value=value)

        try:
            locator.click(timeout=5000, force=True)
            locator.fill("", timeout=5000, force=True)
            locator.fill(value, timeout=10000, force=True)
            return
        except Exception as exc:
            self._log("locator_fill_fallback", error=str(exc), value=value)

        locator.evaluate(
            """
            (el, value) => {
              const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
              const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
              descriptor.set.call(el, '');
              el.dispatchEvent(new Event('input', { bubbles: true }));
              descriptor.set.call(el, value);
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              el.focus();
            }
            """,
            value,
        )

    def _set_locator_value(self, locator, value: str) -> None:
        locator.evaluate(
            """
            (el, value) => {
              const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
              const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
              descriptor.set.call(el, value);
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              el.focus();
            }
            """,
            value,
        )

    def read_address_candidates(self) -> list[str]:
        return [item["text"] for item in self.read_address_candidate_items()]

    def _read_candidates_after_fill(self, kind: str, address: str, locator) -> list[dict[str, Any]]:
        candidate_items = self.read_address_candidate_items(kind, timeout_seconds=5)
        if candidate_items:
            return candidate_items

        for attempt in range(1, 3):
            self._log(
                "address_candidates_retry",
                kind=kind,
                attempt=attempt,
                reason="no_visible_address_candidate_rows",
            )
            try:
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(250)
                locator = self._route_address_input(kind)
                self._fill_locator(locator, address, delay=45)
                self.page.wait_for_timeout(1400 + attempt * 300)
            except Exception as exc:
                self._log("address_candidates_retry_type_failed", kind=kind, attempt=attempt, error=str(exc))
            candidate_items = self.read_address_candidate_items(kind, timeout_seconds=5)
            if candidate_items:
                return candidate_items

        if kind == "from":
            self._log("address_candidates_no_reload", kind=kind, reason="from_address_has_no_candidates")
        return candidate_items

    @staticmethod
    def _find_candidate_item(candidate_items: list[dict[str, Any]], candidate_text: str) -> dict[str, Any] | None:
        candidate_norm = re.sub(r"\s+", "", candidate_text or "")
        return next(
            (item for item in candidate_items if re.sub(r"\s+", "", item.get("text", "")) == candidate_norm),
            None,
        )

    def read_address_candidate_items(
        self,
        kind: str | None = None,
        timeout_seconds: int | float = 8,
    ) -> list[dict[str, Any]]:
        candidates = []
        deadline = time.time() + timeout_seconds
        row_index = 0 if kind == "from" else 1 if kind == "to" else None
        while time.time() < deadline:
            candidates = self.page.evaluate(
            """
            (rowIndex) => {
              const visible = (el) => {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
              };
              let inputRect = null;
              if (rowIndex !== null) {
                const inputs = Array.from(document.querySelectorAll('input[placeholder*="选择省市区"]'))
                  .filter(visible)
                  .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
                if (inputs[rowIndex]) inputRect = inputs[rowIndex].getBoundingClientRect();
              }
              const rowSelector = '[class*="itemlists-row"], [class*="auto-complete-box"] [class*="row"], [class*="auto-complete-innerbox"] > div, .el-autocomplete-suggestion li, .el-popper li, .el-select-dropdown__item, .ant-select-item-option, [role="option"], .suggestion-item, .address-item, li';
              const selectors = [
                '[class*="itemlists-row"]',
                '[class*="auto-complete-box"] [class*="row"]',
                '[class*="auto-complete-innerbox"] > div',
                '.el-autocomplete-suggestion li',
                '.el-popper li',
                '.el-select-dropdown__item',
                '.ant-select-item-option',
                '[role="option"]',
                '.suggestion-item',
                '.address-item',
                'li'
              ];
              const seen = new Set();
              const out = [];
              const stamp = `${Date.now()}-${Math.floor(Math.random() * 1000000)}`;
              let itemIndex = 0;
              for (const selector of selectors) {
                for (const el of document.querySelectorAll(selector)) {
                  const rect = el.getBoundingClientRect();
                  const style = window.getComputedStyle(el);
                  if (rect.width <= 20 || rect.height <= 8 || style.visibility === 'hidden' || style.display === 'none') continue;
                  if (inputRect) {
                    const nearVertically = rect.top >= inputRect.top - 60 && rect.top <= inputRect.top + 520;
                    const nearHorizontally = rect.left <= inputRect.right + 420 && rect.right >= inputRect.left - 180;
                    if (!nearVertically || !nearHorizontally) continue;
                  }
                  const clickNode = el.closest(rowSelector) || el;
                  if (clickNode.querySelector && clickNode.querySelector('input, textarea')) continue;
                  const clickRect = clickNode.getBoundingClientRect();
                  const classParts = [];
                  let classNode = clickNode;
                  for (let i = 0; i < 4 && classNode; i += 1, classNode = classNode.parentElement) {
                    classParts.push(String(classNode.className || ''));
                  }
                  const cls = classParts.join(' ');
                  const text = (clickNode.innerText || clickNode.textContent || el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                  if (!text || text.length < 2 || text.length > 220) continue;
                  if (/下一步|地址识别|快车|用车时间|订单配置|收藏司机|用车原由|地址簿管理|欢迎使用货拉拉|车型选择|货运路线|联系人|联系电话|地址备注|新增地点|号码保护|司机多|顺路车|一口价|到场快|价更低|需等待/.test(text)) continue;
                  if (!/(省|市|区|县|镇|乡|路|街道|大道|号|园区|工业园|公司|工厂|学校|村|组|室|楼)/.test(text)) continue;
                  if (!/itemlists-row|auto-complete|autocomplete|suggestion|address|option|select-dropdown|el-popper|ant-select/i.test(cls)) continue;
                  if (!seen.has(text)) {
                    seen.add(text);
                    const id = `huolala-candidate-${stamp}-${itemIndex}`;
                    itemIndex += 1;
                    clickNode.setAttribute('data-huolala-candidate-id', id);
                    out.push({
                      id,
                      text,
                      className: cls,
                      rect: {left: clickRect.left, top: clickRect.top, width: clickRect.width, height: Math.min(clickRect.height, 80)}
                    });
                  }
                }
              }
              return out.slice(0, 30);
            }
            """,
            row_index,
            )
            if candidates:
                break
            self.page.wait_for_timeout(400)
        self._log("address_candidates", candidates=candidates)
        return candidates

    def _click_candidate_item(self, item: dict[str, Any]) -> None:
        selector = f'[data-huolala-candidate-id="{item["id"]}"]'
        try:
            locator = self.page.locator(selector).first
            locator.scroll_into_view_if_needed(timeout=3000)
            box = locator.bounding_box(timeout=3000)
            if box:
                target_text = locator.inner_text(timeout=2000).replace("\n", " ").strip()
                x = box["x"] + min(28, max(6, box["width"] / 2))
                y = box["y"] + min(max(8, box["height"] / 2), box["height"] - 4)
                locator.click(
                    timeout=3000,
                    force=True,
                    position={"x": x - box["x"], "y": y - box["y"]},
                )
                self.page.wait_for_timeout(250)
                target = {
                    "text": target_text,
                    "rect": {"left": box["x"], "top": box["y"], "width": box["width"], "height": min(box["height"], 80)},
                    "method": "locator-click",
                }
                self._log("address_candidate_item_clicked", target=target)
                return
        except Exception as exc:
            self._log("address_candidate_mouse_click_failed", item=item, error=str(exc))

        target = self.page.evaluate(
            """
            ({ id }) => {
              const node = document.querySelector(`[data-huolala-candidate-id="${id}"]`);
              if (!node) return null;
              node.scrollIntoView({ block: 'center', inline: 'nearest' });
              const rect = node.getBoundingClientRect();
              const clientX = rect.left + Math.min(24, Math.max(4, rect.width / 2));
              const clientY = rect.top + rect.height / 2;
              const hit = document.elementFromPoint(clientX, clientY) || node;
              const target = hit.closest('[class*="itemlists-row"], [class*="auto-complete-box"] [class*="row"], [class*="auto-complete-innerbox"] > div, li, [role="option"], .el-select-dropdown__item, .suggestion-item, .address-item') || hit || node;
              for (const type of ['pointerover', 'pointerenter', 'mouseover', 'mousemove', 'pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
                target.dispatchEvent(new MouseEvent(type, {
                  bubbles: true,
                  cancelable: true,
                  view: window,
                  clientX,
                  clientY,
                }));
              }
              return {
                text: (target.innerText || target.textContent || node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim(),
                rect: {left: rect.left, top: rect.top, width: rect.width, height: Math.min(rect.height, 80)},
                method: 'js-events'
              };
            }
            """,
            {"id": item["id"]},
        )
        if target:
            rect = target["rect"]
            self.page.mouse.move(rect["left"] + rect["width"] / 2, rect["top"] + rect["height"] / 2)
            self.page.mouse.down()
            self.page.wait_for_timeout(80)
            self.page.mouse.up()
            self._log("address_candidate_item_clicked", target=target)
        else:
            self._click_candidate(item["text"])

    def select_vehicle(self, web_length: str, requirements: tuple[str, ...]) -> dict[str, Any]:
        self._click_text(web_length)
        self.page.wait_for_timeout(500)

        warning = ""
        desired_requirements = tuple(self._canonical_requirement(name) for name in requirements)
        for requirement in desired_requirements:
            self._set_requirement_checked(requirement, True)
            self.page.wait_for_timeout(250)

        for _ in range(2):
            changed = False
            for checked in self.current_checked_requirements():
                if checked not in desired_requirements:
                    self._set_requirement_checked(checked, False)
                    self.page.wait_for_timeout(250)
                    changed = True
            if not changed:
                break

        if not desired_requirements:
            warning = "车型规则未配置网页车型要求，已清空网页默认勾选"

        checked_now = self.current_checked_requirements()
        unexpected = [checked for checked in checked_now if checked not in desired_requirements]
        if unexpected:
            warning = (warning + "；" if warning else "") + "仍有未配置车型要求未取消: " + "、".join(unexpected)
        self._log(
            "vehicle_selected",
            web_length=web_length,
            desired_requirements=list(desired_requirements),
            checked_requirements=checked_now,
            warning=warning,
        )
        return {"checked_requirements": checked_now, "warning": warning}

    def current_checked_requirements(self) -> list[str]:
        checked = self.page.evaluate(
            """
            (definitions) => {
              const out = [];
              const nodes = Array.from(document.querySelectorAll('label, .el-checkbox, .ant-checkbox-wrapper'));
              for (const item of definitions) {
                for (const node of nodes) {
                  const text = (node.innerText || node.textContent || '').replace(/\\s+/g, '').trim();
                  if (!item.aliases.some((alias) => text.includes(alias))) continue;
                  const input = node.querySelector('input[type="checkbox"]');
                  const className = node.className || '';
                  const aria = node.getAttribute('aria-checked');
                  const checked = (input && input.checked) || aria === 'true' || /is-checked|checked/.test(String(className));
                  if (checked && !out.includes(item.name)) out.push(item.name);
                }
              }
              return out;
            }
            """,
            self._requirement_definitions(),
        )
        return checked

    def read_quote(self, timeout_seconds: int = 35) -> QuoteSnapshot:
        deadline = time.time() + timeout_seconds
        last_text = ""
        while time.time() < deadline:
            body = self.page.locator("body").inner_text(timeout=5000)
            last_text = body
            if "计价中" in body or "计算中" in body:
                self.page.wait_for_timeout(800)
                continue
            if "接口请求超时" in body:
                raise RuntimeError("货拉拉接口请求超时，未读取报价，避免使用旧报价")
            distance_text = self._extract_labeled_text(body, "总里程")
            price_text = self._extract_labeled_text(body, "运费一口价")
            distance = parse_total_distance(distance_text)
            price = parse_fixed_price(price_text)
            if distance is not None and price is not None:
                service = self._read_selected_quote_service()
                snapshot = QuoteSnapshot(
                    distance=distance,
                    price=price,
                    raw_distance_text=distance_text,
                    raw_price_text=price_text,
                    service=service,
                )
                self._log("quote_read", **asdict(snapshot))
                return snapshot
            self.page.wait_for_timeout(800)
        raise RuntimeError(f"超时未读取到总里程或运费一口价。页面文本片段: {last_text[-500:]}")

    def _route_address_input(self, kind: str):
        candidates = self._address_input_candidates()
        if len(candidates) < 2:
            raise RuntimeError(f"找不到左侧发/收地址栏，候选输入框: {candidates}")
        index = 0 if kind == "from" else 1
        chosen = candidates[index]
        self._log("route_address_input_selected", kind=kind, candidate=chosen, all_candidates=candidates)
        if chosen.get("id"):
            return self.page.locator(f'input[data-huolala-route-input-id="{chosen["id"]}"]').first
        return self.page.locator("input").nth(chosen["index"])

    def _address_input_candidates(self) -> list[dict[str, Any]]:
        raw = self.page.evaluate(
            """
            () => {
              const viewportWidth = window.innerWidth || document.documentElement.clientWidth || 1600;
              const inputs = Array.from(document.querySelectorAll('input'));
              const rows = [];
              function aroundText(el) {
                let text = '';
                let node = el;
                for (let i = 0; i < 5 && node; i += 1) {
                  text += ' ' + (node.innerText || node.textContent || '');
                  node = node.parentElement;
                }
                return text.replace(/\\s+/g, ' ').trim().slice(0, 600);
              }
              inputs.forEach((el, index) => {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                if (rect.width <= 40 || rect.height <= 10 || style.visibility === 'hidden' || style.display === 'none') return;
                const type = el.getAttribute('type') || '';
                if (['radio', 'checkbox', 'hidden', 'search'].includes(type)) return;
                const text = aroundText(el);
                const placeholder = el.getAttribute('placeholder') || '';
                const value = el.value || '';
                const className = typeof el.className === 'string' ? el.className : '';
                const joined = `${text} ${placeholder} ${value}`;
                let score = 0;
                if (/选择省市区/.test(placeholder)) score += 500;
                if (/styinput|home-order-input-custom|auto-complete/i.test(className)) score += 120;
                if (/地址|发|收/.test(joined)) score += 80;
                if (/货运路线/.test(joined)) score += 40;
                if (/地址识别/.test(joined)) score -= 300;
                if (/联系人|联系电话|地址备注/.test(joined)) score -= 180;
                if (rect.left > viewportWidth * 0.65) score -= 120;
                score -= Math.floor(rect.left / 30);
                const id = `route-${Date.now()}-${index}`;
                el.setAttribute('data-huolala-route-input-id', id);
                rows.push({
                  id,
                  index,
                  score,
                  type,
                  placeholder,
                  value,
                  className,
                  text,
                  rect: {left: rect.left, top: rect.top, width: rect.width, height: rect.height}
                });
              });
              return rows;
            }
            """
        )
        candidates = [
            item
            for item in raw
            if item["score"] > 250
            and "地址识别" not in item.get("text", "")
            and item["rect"]["left"] < 900
            and "选择省市区" in item.get("placeholder", "")
        ]
        candidates.sort(key=lambda item: (item["rect"]["top"], item["rect"]["left"]))
        return candidates[:4]

    def _read_address_input_value(self, kind: str) -> str:
        try:
            return self._route_address_input(kind).input_value(timeout=3000).strip()
        except Exception:
            return ""

    def _route_address_inputs_dirty(self) -> bool:
        try:
            state = self.page.evaluate(
                """
                () => {
                  const visible = (el) => {
                    const rect = el.getBoundingClientRect();
                    const style = window.getComputedStyle(el);
                    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
                  };
                  const values = Array.from(document.querySelectorAll('input[placeholder*="选择省市区"]'))
                    .filter(visible)
                    .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
                    .slice(0, 2)
                    .map((el) => (el.value || '').trim());
                  return { values };
                }
                """
            )
            return any(state.get("values", [])) or self._address_dropdown_visible("from") or self._address_dropdown_visible("to")
        except Exception:
            return False

    def _address_dropdown_visible(self, kind: str | None = None) -> bool:
        try:
            return bool(
                self.page.evaluate(
                    """
                    (rowIndex) => {
                      const visible = (el) => {
                        const rect = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
                      };
                      let inputRect = null;
                      if (rowIndex !== null) {
                        const inputs = Array.from(document.querySelectorAll('input[placeholder*="选择省市区"]'))
                          .filter(visible)
                          .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
                        if (inputs[rowIndex]) inputRect = inputs[rowIndex].getBoundingClientRect();
                      }
                      const nodes = Array.from(document.querySelectorAll('[class*="itemlists-row"], [class*="auto-complete-box"], [class*="auto-complete-innerbox"]'));
                      return nodes.some((node) => {
                        const rect = node.getBoundingClientRect();
                        const style = window.getComputedStyle(node);
                        const text = (node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (inputRect) {
                          const nearVertically = rect.top >= inputRect.top - 40 && rect.top <= inputRect.top + 520;
                          const nearHorizontally = rect.left <= inputRect.right + 420 && rect.right >= inputRect.left - 180;
                          if (!nearVertically || !nearHorizontally) return false;
                        }
                        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' && text.length > 4;
                      });
                    }
                    """,
                    0 if kind == "from" else 1 if kind == "to" else None,
                )
            )
        except Exception:
            return False

    def _read_final_route_address(self, kind: str) -> str:
        row_index = 0 if kind == "from" else 1
        try:
            value = self.page.evaluate(
                """
                (rowIndex) => {
                  const clean = (text) => (text || '').replace(/\\s+/g, ' ').trim();
                  const inputs = Array.from(document.querySelectorAll('input[placeholder*="选择省市区"]'))
                    .map((el) => {
                      const rect = el.getBoundingClientRect();
                      return { el, rect };
                    })
                    .filter((item) => item.rect.width > 0 && item.rect.height > 0)
                    .sort((a, b) => a.rect.top - b.rect.top);
                  const input = inputs[rowIndex] && inputs[rowIndex].el;
                  if (!input) return '';
                  const parts = [];
                  const inputValue = clean(input.value);
                  if (inputValue) parts.push(inputValue);

                  let node = input;
                  for (let i = 0; i < 8 && node; i += 1, node = node.parentElement) {
                    const rect = node.getBoundingClientRect();
                    const text = clean(node.innerText || node.textContent || '');
                    if (!text || text.length > 260 || rect.height > 180) continue;
                    if (/地址识别|地址簿|删除/.test(text)) continue;
                    if (!/[省市区县路街镇号园公司学校店村]/.test(text)) continue;
                    parts.push(text);
                  }
                  const seen = new Set();
                  return parts
                    .flatMap((part) => part.split(/\\s+/))
                    .filter((part) => part && !seen.has(part) && seen.add(part))
                    .join(' ')
                    .trim();
                }
                """,
                row_index,
            )
            return value.strip()
        except Exception as exc:
            self._log("read_final_route_address_failed", kind=kind, error=str(exc))
            return ""

    def _click_candidate(self, text: str) -> None:
        target = self.page.evaluate(
            """
            (target) => {
              const targetText = String(target || '').trim();
              const targetNorm = targetText.replace(/\\s+/g, '');
              const nodes = Array.from(document.querySelectorAll('[class*="itemlists-row"], [class*="auto-complete-box"] [class*="row"], [class*="auto-complete-innerbox"] > div, li, [role="option"], .el-select-dropdown__item, .suggestion-item, .address-item'));
              const matches = [];
              for (const node of nodes) {
                const rect = node.getBoundingClientRect();
                const style = window.getComputedStyle(node);
                const cls = String(node.className || '');
                const text = (node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim();
                if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') continue;
                if (!text || text.length < 4) continue;
                if (/地址识别|地址簿|删除|顺序|联系人|联系电话|操作/.test(text)) continue;
                const textNorm = text.replace(/\\s+/g, '');
                let rank = 9999;
                if (textNorm === targetNorm) rank = 0;
                else if (textNorm.includes(targetNorm) && textNorm.length <= targetNorm.length + 20) rank = 1;
                else if (targetNorm.includes(textNorm) && textNorm.length >= Math.min(10, targetNorm.length)) rank = 2;
                else continue;
                if (/itemlists-row/.test(cls)) rank -= 0.5;
                matches.push({
                  rank,
                  extraLength: Math.abs(textNorm.length - targetNorm.length),
                  top: rect.top,
                  node,
                  item: {
                    text,
                    rect: {
                      left: rect.left,
                      top: rect.top,
                      width: rect.width,
                      height: Math.min(rect.height, 80)
                    }
                  }
                });
              }
              matches.sort((a, b) => (a.rank - b.rank) || (a.extraLength - b.extraLength) || (a.top - b.top));
              if (!matches.length) return null;
              const best = matches[0];
              const node = best.node;
              node.scrollIntoView({ block: 'center', inline: 'nearest' });
              const rect = node.getBoundingClientRect();
              const clientX = rect.left + Math.min(24, Math.max(4, rect.width / 2));
              const clientY = rect.top + rect.height / 2;
              for (const type of ['mouseover', 'mousemove', 'mousedown', 'mouseup', 'click']) {
                node.dispatchEvent(new MouseEvent(type, {
                  bubbles: true,
                  cancelable: true,
                  view: window,
                  clientX,
                  clientY,
                }));
              }
              return {
                text: best.item.text,
                rect: {
                  left: rect.left,
                  top: rect.top,
                  width: rect.width,
                  height: Math.min(rect.height, 80)
                }
              };
            }
            """,
            text,
        )
        if target:
            rect = target["rect"]
            self.page.mouse.move(rect["left"] + rect["width"] / 2, rect["top"] + rect["height"] / 2)
            self.page.mouse.down()
            self.page.wait_for_timeout(80)
            self.page.mouse.up()
            self._log("address_candidate_mouse_clicked", target=target)
        else:
            self.page.get_by_text(text, exact=False).first.click(timeout=5000)

    def _click_text(self, text: str) -> None:
        try:
            self.page.get_by_text(text, exact=True).first.click(timeout=5000)
        except Exception:
            self.page.get_by_text(text, exact=False).first.click(timeout=5000)

    def _read_selected_quote_service(self) -> str:
        try:
            return str(
                self.page.evaluate(
                    """
                    () => {
                      const serviceNames = ['特快', '快车', '顺路车', '用户出价'];
                      const serviceSet = new Set(serviceNames);
                      const cards = [];
                      const nodes = Array.from(document.querySelectorAll('div, label, section, li, article'));
                      const isBlue = (color) => {
                        const match = String(color || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                        if (!match) return false;
                        const r = Number(match[1]);
                        const g = Number(match[2]);
                        const b = Number(match[3]);
                        return b > 140 && b > r + 30 && b > g + 10;
                      };
                      for (const node of nodes) {
                        const rect = node.getBoundingClientRect();
                        const style = window.getComputedStyle(node);
                        if (rect.width <= 80 || rect.height <= 40) continue;
                        if (rect.width > 460 || rect.height > 220) continue;
                        if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity || 1) === 0) continue;
                        const text = (node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (!/一口价\\s*\\d+(?:\\.\\d+)?\\s*元?/.test(text)) continue;
                        const matched = serviceNames.filter((name) => text.replace(/\\s+/g, '').includes(name));
                        if (matched.length !== 1 || !serviceSet.has(matched[0])) continue;
                        let score = 0;
                        const input = node.querySelector('input[type="radio"], input[type="checkbox"]');
                        if (input && input.checked) score += 20;
                        const aria = node.getAttribute('aria-checked') || node.getAttribute('aria-selected');
                        if (aria === 'true') score += 10;
                        let classNode = node;
                        for (let i = 0; i < 4 && classNode; i += 1, classNode = classNode.parentElement) {
                          const cls = String(classNode.className || '');
                          if (/selected|active|checked|is-checked|is-active/i.test(cls)) score += 5;
                        }
                        if (isBlue(style.borderTopColor) || isBlue(style.borderRightColor) || isBlue(style.borderBottomColor) || isBlue(style.borderLeftColor) || isBlue(style.outlineColor)) score += 8;
                        if (String(style.boxShadow || '').includes('rgb') && isBlue(style.boxShadow)) score += 3;
                        cards.push({ service: matched[0], score, area: rect.width * rect.height, text });
                      }
                      cards.sort((a, b) => (b.score - a.score) || (a.area - b.area));
                      if (!cards.length || cards[0].score <= 0) return '';
                      return cards[0].service;
                    }
                    """
                )
            )
        except Exception:
            return ""

    def _set_requirement_checked(self, name: str, desired: bool) -> None:
        name = self._canonical_requirement(name)
        state = self._requirement_checked(name)
        if state is desired:
            return
        aliases = self._requirement_aliases(name)
        clicked = self.page.evaluate(
            """
            ({ aliases }) => {
              const nodes = Array.from(document.querySelectorAll('label, .el-checkbox, .ant-checkbox-wrapper'));
              for (const node of nodes) {
                const text = (node.innerText || node.textContent || '').replace(/\\s+/g, '').trim();
                if (!aliases.some((alias) => text.includes(alias))) continue;
                node.click();
                return text;
              }
              return '';
            }
            """,
            {"aliases": aliases},
        )
        if clicked:
            self._log("requirement_toggled", name=name, desired=desired, clicked=clicked)
            return
        try:
            for alias in aliases:
                candidate = self.page.locator("label").filter(has_text=alias).first
                if candidate.count():
                    candidate.click(timeout=5000)
                    return
        except Exception:
            self._click_text(name)

    def _requirement_checked(self, name: str) -> bool:
        name = self._canonical_requirement(name)
        return bool(
            self.page.evaluate(
                """
                ({ aliases }) => {
                  const nodes = Array.from(document.querySelectorAll('label, .el-checkbox, .ant-checkbox-wrapper'));
                  for (const node of nodes) {
                    const text = (node.innerText || node.textContent || '').replace(/\\s+/g, '').trim();
                    if (!aliases.some((alias) => text.includes(alias))) continue;
                    const input = node.querySelector('input[type="checkbox"]');
                    const className = node.className || '';
                    const aria = node.getAttribute('aria-checked');
                    return Boolean((input && input.checked) || aria === 'true' || /is-checked|checked/.test(String(className)));
                  }
                  return false;
                }
                """,
                {"aliases": self._requirement_aliases(name)},
            )
        )

    def _canonical_requirement(self, name: str) -> str:
        compact = re.sub(r"\s+", "", name)
        for canonical, aliases in REQUIREMENT_ALIASES.items():
            if compact == canonical or compact in aliases:
                return canonical
        return compact

    def _requirement_aliases(self, name: str) -> list[str]:
        canonical = self._canonical_requirement(name)
        return list(REQUIREMENT_ALIASES.get(canonical, (canonical,)))

    def _requirement_definitions(self) -> list[dict[str, Any]]:
        return [{"name": name, "aliases": list(aliases)} for name, aliases in REQUIREMENT_ALIASES.items()]

    def _extract_labeled_text(self, body: str, label: str) -> str:
        pattern = re.compile(rf"{re.escape(label)}\\s*[:：]?\\s*(\\d+(?:\\.\\d+)?)\\s*(?:公里|元)?")
        match = pattern.search(body)
        if match:
            suffix = "公里" if label == "总里程" else "元"
            return f"{label}{match.group(1)}{suffix}"
        index = body.find(label)
        if index < 0:
            return ""
        return body[index : index + 80]

    def _log(self, event: str, **payload: Any) -> None:
        if self.logger:
            compact = " ".join(f"{key}={value!r}" for key, value in payload.items() if key not in {"candidates", "all_candidates"})
            self.logger.info("%s %s", event, compact)
        if self.jsonl:
            self.jsonl.write(event, **payload)


def find_edge_path() -> Path:
    for path in EDGE_PATHS:
        if path.exists():
            return path
    raise FileNotFoundError("未找到 Microsoft Edge: " + ", ".join(str(path) for path in EDGE_PATHS))
