const state = {
  jobId: null,
  pollTimer: null,
  resultPath: "",
  logDir: "",
  loginConfirmed: false,
};

const $ = (id) => document.getElementById(id);

const els = {
  chooseExcel: $("chooseExcel"),
  filePicker: $("filePicker"),
  excelPath: $("excelPath"),
  sampleFiles: $("sampleFiles"),
  previewButton: $("previewButton"),
  previewRows: $("previewRows"),
  sheetSummary: $("sheetSummary"),
  rulesStatus: $("rulesStatus"),
  strategy: $("strategy"),
  startRow: $("startRow"),
  rowCount: $("rowCount"),
  maxVehicles: $("maxVehicles"),
  runButton: $("runButton"),
  pauseButton: $("pauseButton"),
  cancelButton: $("cancelButton"),
  progressBar: $("progressBar"),
  progressLabel: $("progressLabel"),
  jobState: $("jobState"),
  resultExcel: $("resultExcel"),
  openResult: $("openResult"),
  openFolder: $("openFolder"),
  loginModal: $("loginModal"),
  confirmLoginButton: $("confirmLoginButton"),
  cancelLoginButton: $("cancelLoginButton"),
  sampleRows: $("sampleRows"),
  sampleSummary: $("sampleSummary"),
  dataSummary: $("dataSummary"),
  jobId: $("jobId"),
  savedRows: $("savedRows"),
  quoteCount: $("quoteCount"),
  failedRows: $("failedRows"),
  currentRow: $("currentRow"),
  currentSupplier: $("currentSupplier"),
  currentVehicle: $("currentVehicle"),
  logMeta: $("logMeta"),
  logOutput: $("logOutput"),
};

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  loadDefaults();
});

function bindEvents() {
  els.chooseExcel.addEventListener("click", chooseExcel);
  els.filePicker.addEventListener("change", uploadSelectedExcel);
  els.previewButton.addEventListener("click", previewWorkbook);
  els.runButton.addEventListener("click", startRun);
  els.pauseButton.addEventListener("click", togglePause);
  els.cancelButton.addEventListener("click", cancelRun);
  els.confirmLoginButton.addEventListener("click", confirmJobLogin);
  els.cancelLoginButton.addEventListener("click", cancelRun);
  els.openResult.addEventListener("click", () => openPath(state.resultPath, "file"));
  els.openFolder.addEventListener("click", () => openPath(state.resultPath, "folder"));
}

function chooseExcel() {
  els.filePicker.value = "";
  els.filePicker.click();
}

async function uploadSelectedExcel() {
  const file = els.filePicker.files && els.filePicker.files[0];
  if (!file) return;

  const lowerName = file.name.toLowerCase();
  if (!lowerName.endsWith(".xlsx") && !lowerName.endsWith(".xlsm")) {
    toast("请选择 .xlsx 或 .xlsm 文件", "error");
    return;
  }

  setControlsBusy(true);
  setStateText("正在上传 Excel", "warn");
  try {
    const data = await apiUpload(`/api/upload-excel?name=${encodeURIComponent(file.name)}`, file);
    els.excelPath.value = data.path;
    logLine(`已添加 Excel：${data.filename}，${formatSize(data.size)}`);
    await previewWorkbook();
  } catch (error) {
    setStateText("添加失败", "error");
    toast(error.message, "error");
    logLine(error.message);
  } finally {
    setControlsBusy(false);
  }
}

async function loadDefaults() {
  setStateText("加载默认配置", "warn");
  try {
    const data = await apiGet("/api/defaults");
    state.logDir = data.log_dir || "";
    els.sampleFiles.innerHTML = "";
    for (const sample of data.samples || []) {
      const option = document.createElement("option");
      option.value = sample;
      els.sampleFiles.appendChild(option);
    }
    if (!els.excelPath.value && data.samples && data.samples.length) {
      els.excelPath.value = data.samples.find((item) => item.includes("F3")) || data.samples[0];
      }
      setRulesStatus(data.rule_count, data.enabled_rule_count);
      if (data.active_job) {
        attachJob(data.active_job);
        logLine(`已接回正在运行的任务：${data.active_job.id}`);
      } else {
        setStateText("就绪", "ok");
      }
  } catch (error) {
    setStateText("加载失败", "error");
    toast(error.message, "error");
  }
}

async function previewWorkbook() {
  const excel = els.excelPath.value.trim();
  if (!excel) {
    toast("请先添加或填写 Excel 文件路径", "error");
    return;
  }
  setControlsBusy(true);
  setStateText("正在识别字段", "warn");
  try {
    const data = await apiPost("/api/preview", { excel });
    renderPreviewRows(data.preview_rows || []);
    renderSampleRows(data.sample_rows || []);
    els.sampleSummary.textContent = `全部 ${data.sample_rows?.length || 0} 行`;
    els.startRow.value = data.field_map.data_start_row;
    els.rowCount.value = data.row_count || 1;
    els.sheetSummary.textContent = `工作表：${data.field_map.sheet_name}；表头行：${data.field_map.header_row}`;
    els.dataSummary.textContent = `数据行：${data.row_count}；车型列：${data.field_map.vehicle_columns.length}`;
    if (data.rules) {
      setRulesStatus(data.rules.count, data.rules.enabled_count, data.rules.matched_vehicle_count);
    }
    setStateText("字段识别完成", "ok");
    logLine(`字段识别完成：${data.excel}`);
  } catch (error) {
    setStateText("识别失败", "error");
    toast(error.message, "error");
    logLine(error.message);
  } finally {
    setControlsBusy(false);
  }
}

function renderPreviewRows(rows) {
  els.previewRows.innerHTML = rows.length
    ? rows
        .map(
          (row) => `
            <tr>
              <td>${escapeHtml(row.type)}</td>
              <td>${escapeHtml(row.column)}</td>
              <td>${escapeHtml(row.header)}</td>
              <td>${escapeHtml(row.mapping)}</td>
              <td>${statusCell(row.status)}</td>
            </tr>
          `,
        )
        .join("")
    : `<tr><td class="empty" colspan="5">没有识别结果</td></tr>`;
}

function renderSampleRows(rows) {
  els.sampleRows.innerHTML = rows.length
    ? rows
        .map(
          (row) => `
            <tr>
              <td>${row.row}</td>
              <td>${escapeHtml(row.supplier)}</td>
              <td>${escapeHtml(row.from_address)}</td>
              <td>${escapeHtml(row.to_address)}</td>
            </tr>
          `,
        )
        .join("")
    : `<tr><td class="empty" colspan="4">没有数据行</td></tr>`;
}

async function startRun() {
  if (!els.excelPath.value.trim()) {
    toast("请先添加 Excel 文件", "error");
    return;
  }
  resetProgress();
  setControlsBusy(true);
  setStateText("正在打开货拉拉", "warn");
  try {
    const data = await apiPost("/api/run", runPayload());
    state.jobId = data.job.id;
    els.jobId.textContent = data.job.id;
    els.pauseButton.disabled = true;
    els.pauseButton.dataset.action = "pause";
    els.pauseButton.textContent = "暂停";
    els.cancelButton.disabled = false;
    setStateText("等待登录确认", "warn");
    logLine(`任务启动：${data.job.id}`);
    showLoginModal();
    startPolling();
  } catch (error) {
    setControlsBusy(false);
    setStateText("启动失败", "error");
    toast(error.message, "error");
    logLine(error.message);
    if (error.message.includes("已有任务正在运行")) {
      await reconnectActiveJob();
    }
  }
}

function attachJob(job) {
  state.jobId = job.id;
  els.jobId.textContent = job.id;
  els.excelPath.value = job.excel || els.excelPath.value;
  renderJob(job);
  if (["queued", "refreshing", "running", "paused"].includes(job.status)) {
    setControlsBusy(true);
    startPolling();
  }
}

async function reconnectActiveJob() {
  try {
    const data = await apiGet("/api/active-job");
    if (data.job) {
      attachJob(data.job);
      toast(`已接回任务：${data.job.id}`, "success");
    }
  } catch (error) {
    logLine(`接回任务失败：${error.message}`);
  }
}

async function confirmJobLogin() {
  if (!state.jobId) return;
  try {
    const data = await apiPost(`/api/jobs/${state.jobId}/confirm-login`, {});
    renderJob(data.job);
    hideLoginModal();
    setStateText("运行中", "warn");
    logLine("已确认登录，工具开始接管货拉拉页面。");
  } catch (error) {
    toast(error.message, "error");
    logLine(error.message);
  }
}

async function togglePause() {
  if (!state.jobId) return;
  const shouldResume = els.pauseButton.dataset.action === "resume";
  const action = shouldResume ? "resume" : "pause";
  try {
    const data = await apiPost(`/api/jobs/${state.jobId}/${action}`, {});
    renderJob(data.job);
    toast(shouldResume ? "已继续" : "已暂停", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function cancelRun() {
  if (!state.jobId) return;
  try {
    const data = await apiPost(`/api/jobs/${state.jobId}/cancel`, {});
    renderJob(data.job);
    hideLoginModal();
    toast("已请求停止整个任务", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

function startPolling() {
  stopPolling();
  pollJob();
  state.pollTimer = window.setInterval(pollJob, 1800);
}

function stopPolling() {
  if (state.pollTimer) {
    window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function pollJob() {
  if (!state.jobId) return;
  try {
    const data = await apiGet(`/api/jobs/${state.jobId}`);
    renderJob(data.job);
    if (["succeeded", "failed", "cancelled"].includes(data.job.status)) {
      stopPolling();
      setControlsBusy(false);
      els.pauseButton.disabled = true;
      els.pauseButton.dataset.action = "pause";
      els.pauseButton.textContent = "暂停";
      els.cancelButton.disabled = true;
      hideLoginModal();
      const ok = data.job.status === "succeeded";
      setStateText(statusText(data.job.status), ok ? "ok" : "error");
      toast(statusText(data.job.status), ok ? "success" : "error");
    }
  } catch (error) {
    stopPolling();
    setControlsBusy(false);
    setStateText("状态异常", "error");
    toast(error.message, "error");
  }
}

function renderJob(job) {
  const progress = job.progress || {};
  const percent = clampPercent(progress.percent);
  const isRunning = job.status === "running";
  const isPaused = job.status === "paused";
  const isTerminal = ["succeeded", "failed", "cancelled"].includes(job.status);
  els.progressBar.style.width = `${percent}%`;
  els.progressBar.classList.toggle("has-progress", percent > 0);
  els.progressBar.title = `${formatPercent(percent)}%`;
  els.progressLabel.textContent = formatProgressLabel(progress, percent, job.status);
  els.savedRows.textContent = progress.saved_rows || 0;
  els.quoteCount.textContent = progress.quote_count || 0;
  els.failedRows.textContent = progress.failed_rows || 0;
  els.currentRow.textContent = progress.current_row || "-";
  els.currentSupplier.textContent = progress.current_supplier || "-";
  els.currentVehicle.textContent = progress.current_vehicle || "-";
  els.jobState.textContent = statusText(job.status);
  els.logMeta.textContent = statusText(job.status);
  els.pauseButton.disabled = !(isRunning || isPaused);
  els.pauseButton.dataset.action = isPaused ? "resume" : "pause";
  els.pauseButton.textContent = isPaused ? "继续" : "暂停";
  els.cancelButton.disabled = !["queued", "refreshing", "running", "paused"].includes(job.status);
  state.resultPath = job.result_excel || state.resultPath || "";
  if (state.resultPath) {
    els.resultExcel.value = state.resultPath;
    els.openResult.disabled = false;
    els.openFolder.disabled = false;
  } else if (isTerminal) {
    els.resultExcel.value = job.status === "succeeded" ? "结果文件路径未识别，请查看实时日志" : "任务未生成结果文件";
    els.openResult.disabled = true;
    els.openFolder.disabled = true;
  }
  const text = formatActivityLog(job.activity_log, job.stderr_tail, job.stdout_tail, job.error);
  if (text) {
    els.logOutput.textContent = text;
    els.logOutput.scrollTop = els.logOutput.scrollHeight;
  }
}

function clampPercent(value) {
  const number = Number(value || 0);
  if (!Number.isFinite(number)) return 0;
  return Math.max(0, Math.min(100, number));
}

function formatPercent(value) {
  const number = clampPercent(value);
  return Number.isInteger(number) ? String(number) : number.toFixed(1);
}

function formatProgressLabel(progress, percent, status) {
  const rows = Number(progress.rows || 0);
  const saved = Number(progress.saved_rows || 0);
  const quotes = Number(progress.quote_count || 0);
  const currentIndex = Number(progress.current_row_index || 0);
  const running = ["running", "paused"].includes(status);

  if (status === "succeeded") {
    return `已完成，已保存 ${saved}/${rows || saved} 行，${formatPercent(percent || 100)}%`;
  }
  if (status === "failed") {
    return `运行失败，已保存 ${saved}/${rows || saved} 行，${formatPercent(percent)}%`;
  }
  if (status === "cancelled") {
    return `已停止，已保存 ${saved}/${rows || saved} 行，${formatPercent(percent)}%`;
  }
  if (!running) return statusText(status);

  const parts = [];
  if (currentIndex && rows) {
    parts.push(`正在第 ${currentIndex}/${rows} 行`);
  }
  parts.push(`已保存 ${saved}/${rows || 0} 行`);
  parts.push(`${formatPercent(percent)}%`);
  if (quotes) {
    parts.push(`已读取 ${quotes} 个报价`);
  }
  if (status === "paused") {
    parts.push("已暂停");
  }
  return parts.join("，");
}

function formatActivityLog(activityLog, stderrTail, stdoutTail, error) {
  const activity = String(activityLog || "").trim();
  if (activity) return activity;

  const raw = `${stderrTail || ""}\n${stdoutTail || ""}`;
  const lines = [];
  const seen = new Set();
  const add = (message) => {
    const clean = String(message || "").replace(/\s+/g, " ").trim();
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    lines.push(clean);
  };

  for (const line of raw.split(/\r?\n/)) {
    const text = line.replace(/^.*?\[(INFO|ERROR|WARNING)\]\s*/, "").trim();
    let match = text.match(/输出 Excel:\s*(.+)$/);
    if (match) {
      add(`已创建结果副本：${match[1]}`);
      continue;
    }
    if (text.includes("browser_started")) {
      add("已打开货拉拉企业版页面。");
      continue;
    }
    if (text.includes("login_waiting_for_web_confirmation")) {
      add("等待你在货拉拉页面完成登录，然后回到工具点击“已成功登录，继续”。");
      continue;
    }
    if (text.includes("login_confirmed_by_web")) {
      add("已确认登录，开始接管货拉拉页面。");
      continue;
    }
    if (text.includes("order_page_ready")) {
      add("货拉拉同城下单页已准备好。");
      continue;
    }
    match = text.match(/开始处理行\s+(\d+)\s+供应商=(.*)$/);
    if (match) {
      add(`第 ${match[1]} 行：开始处理 ${match[2] || "当前供应商"}`);
      continue;
    }
    if (text.includes("发货城市由网页根据发货地址自动识别")) {
      add("正在填写发货地址。");
      continue;
    }
    if (text.includes("发货地址已选择")) {
      add("发货地址已确认，继续填写到货地址。");
      continue;
    }
    if (text.includes("收货地址已选择")) {
      add("到货地址已确认，开始查询报价。");
      continue;
    }
    match = text.match(/address_filled kind='(from|to)'.*?final='([^']*)'.*?score=([0-9.]+)/);
    if (match) {
      const label = match[1] === "from" ? "发货地址" : "到货地址";
      add(`${label}最终选中：${match[2]}；相似度 ${match[3]}`);
      continue;
    }
    match = text.match(/行\s+(\d+)\s+车型\s+(.+?)\s+开始报价/);
    if (match) {
      add(`第 ${match[1]} 行：开始查询车型 ${match[2]}`);
      continue;
    }
    match = text.match(/vehicle_selected.*?web_length='([^']*)'.*?checked_requirements=\[([^\]]*)\]/);
    if (match) {
      add(`车型已选择：车长 ${match[1]}；车型要求 ${cleanListText(match[2]) || "默认要求"}`);
      continue;
    }
    match = text.match(/quote_read.*?distance=([0-9.]+).*?price=([0-9.]+)/);
    if (match) {
      add(`读取到报价：总里程 ${match[1]} 公里；运费一口价 ${match[2]} 元`);
      continue;
    }
    match = text.match(/报价成功：行\s*(\d+)，车型(.*?)，总里程([0-9.]+)，运费一口价=([0-9.]+)/);
    if (match) {
      add(`第 ${match[1]} 行 ${match[2]}：总里程 ${match[3]} 公里，运费一口价 ${match[4]} 元`);
      continue;
    }
    match = text.match(/行\s+(\d+)\s+已保存/);
    if (match) {
      add(`第 ${match[1]} 行已保存到结果文件。`);
      continue;
    }
    match = text.match(/运行结束:\s*(.+)$/);
    if (match) {
      add(`运行结束，结果文件：${match[1]}`);
      continue;
    }
    if (text.includes("接口请求超时")) {
      add("货拉拉接口请求超时，本次报价没有读取到有效价格。");
      continue;
    }
    if (text.includes("地址或报价流程失败")) {
      add("当前行处理失败，失败原因已写入结果文件。");
    }
  }
  if (error) add(`任务异常：${error}`);
  return lines.slice(-160).join("\n");
}

function cleanListText(value) {
  return Array.from(String(value || "").matchAll(/'([^']+)'/g))
    .map((item) => item[1])
    .join("、");
}

function runPayload() {
  return {
    excel: els.excelPath.value.trim(),
    start_row: els.startRow.value,
    rows: els.rowCount.value,
    strategy: els.strategy.value,
    max_vehicles: els.maxVehicles.value,
    cdp_url: "",
    refresh_before_run: false,
    no_login_prompt: false,
  };
}

async function openPath(path, mode) {
  if (!path) {
    toast("路径为空", "error");
    return;
  }
  try {
    await apiPost("/api/open", { path, mode });
  } catch (error) {
    toast(error.message, "error");
  }
}

function resetProgress() {
  state.resultPath = "";
  els.progressBar.style.width = "0";
  els.progressBar.classList.remove("has-progress");
  els.progressBar.title = "0%";
  els.progressLabel.textContent = "准备打开浏览器";
  els.savedRows.textContent = "0";
  els.quoteCount.textContent = "0";
  els.failedRows.textContent = "0";
  els.currentRow.textContent = "-";
  els.currentSupplier.textContent = "-";
  els.currentVehicle.textContent = "-";
  els.resultExcel.value = "正在生成结果文件...";
  els.openResult.disabled = true;
  els.openFolder.disabled = true;
  els.logOutput.textContent = "";
}

function setControlsBusy(isBusy) {
  els.chooseExcel.disabled = isBusy;
  els.previewButton.disabled = isBusy;
  els.runButton.disabled = isBusy;
}

function showLoginModal() {
  els.loginModal.classList.remove("hidden");
}

function hideLoginModal() {
  els.loginModal.classList.add("hidden");
}

function setRulesStatus(total, enabled, matched) {
  const base = `规则：${enabled || 0}/${total || 0} 启用`;
  els.rulesStatus.textContent = Number.isFinite(matched) ? `${base}，匹配车型列 ${matched}` : base;
}

function setStateText(text, tone) {
  els.jobState.textContent = text;
  els.jobState.className = tone === "error" ? "badge-error" : tone === "warn" ? "badge-warn" : "badge-ok";
}

function statusText(status) {
  return (
    {
      queued: "排队中",
      refreshing: "刷新网页",
      running: "运行中",
      paused: "已暂停",
      succeeded: "已完成",
      failed: "已失败",
      cancelled: "已停止",
    }[status] || status || "未知"
  );
}

function statusCell(status) {
  const tone = status === "会处理" || status === "已识别" || status === "写入分析" ? "badge-ok" : "badge-warn";
  return `<span class="${tone}">${escapeHtml(status)}</span>`;
}

function logLine(message) {
  const now = new Date().toLocaleTimeString();
  els.logOutput.textContent += `[${now}] ${message}\n`;
  els.logOutput.scrollTop = els.logOutput.scrollHeight;
}

async function apiGet(path) {
  const response = await fetch(path);
  return parseResponse(response);
}

async function apiPost(path, payload) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

async function apiUpload(path, file) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  return parseResponse(response);
}

async function parseResponse(response) {
  const data = await response.json();
  if (!response.ok || data.ok === false) {
    throw new Error(data.error || `请求失败: ${response.status}`);
  }
  return data;
}

function toast(message, type = "") {
  const old = document.querySelector(".toast");
  if (old) old.remove();
  const element = document.createElement("div");
  element.className = `toast ${type}`.trim();
  element.textContent = message;
  document.body.appendChild(element);
  window.setTimeout(() => element.remove(), 3200);
}

function formatSize(size) {
  const number = Number(size || 0);
  if (number < 1024) return `${number} B`;
  if (number < 1024 * 1024) return `${(number / 1024).toFixed(1)} KB`;
  return `${(number / 1024 / 1024).toFixed(1)} MB`;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}
