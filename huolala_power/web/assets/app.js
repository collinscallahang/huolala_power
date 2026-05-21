const state = {
  defaults: null,
  preview: null,
  jobId: null,
  pollTimer: null,
};

const $ = (id) => document.getElementById(id);

const els = {
  excelPath: $("excelPath"),
  sampleFiles: $("sampleFiles"),
  sheetName: $("sheetName"),
  strategy: $("strategy"),
  startRow: $("startRow"),
  rowCount: $("rowCount"),
  maxVehicles: $("maxVehicles"),
  cdpUrl: $("cdpUrl"),
  refreshBeforeRun: $("refreshBeforeRun"),
  noLoginPrompt: $("noLoginPrompt"),
  previewButton: $("previewButton"),
  runButton: $("runButton"),
  cancelButton: $("cancelButton"),
  refreshDefaults: $("refreshDefaults"),
  serverStatus: $("serverStatus"),
  previewMeta: $("previewMeta"),
  metrics: $("metrics"),
  fieldMap: $("fieldMap"),
  vehicleRows: $("vehicleRows"),
  vehicleCount: $("vehicleCount"),
  sampleRows: $("sampleRows"),
  jobId: $("jobId"),
  progressBar: $("progressBar"),
  progressText: $("progressText"),
  savedRows: $("savedRows"),
  quoteCount: $("quoteCount"),
  failedRows: $("failedRows"),
  currentRow: $("currentRow"),
  resultExcel: $("resultExcel"),
  logOutput: $("logOutput"),
  logMeta: $("logMeta"),
};

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  loadDefaults();
});

function bindEvents() {
  els.refreshDefaults.addEventListener("click", loadDefaults);
  els.previewButton.addEventListener("click", preview);
  els.runButton.addEventListener("click", runJob);
  els.cancelButton.addEventListener("click", cancelJob);
  els.sheetName.addEventListener("change", () => {
    if (state.preview && els.excelPath.value.trim()) preview();
  });
}

async function loadDefaults() {
  setStatus("加载中", "busy");
  try {
    const data = await apiGet("/api/defaults");
    state.defaults = data;
    els.sampleFiles.innerHTML = "";
    for (const sample of data.samples || []) {
      const option = document.createElement("option");
      option.value = sample;
      els.sampleFiles.appendChild(option);
    }
    if (!els.excelPath.value && data.samples && data.samples.length) {
      const f3 = data.samples.find((item) => item.includes("F3")) || data.samples[0];
      els.excelPath.value = f3;
    }
    els.cdpUrl.value = data.default_cdp_url || els.cdpUrl.value;
    setStatus("就绪", "ok");
  } catch (error) {
    setStatus("异常", "error");
    toast(error.message, "error");
  }
}

async function preview() {
  const excel = els.excelPath.value.trim();
  if (!excel) {
    toast("请填写 Excel 路径", "error");
    return;
  }
  setBusy(true);
  setStatus("预览中", "busy");
  try {
    const data = await apiPost("/api/preview", {
      excel,
      sheet: els.sheetName.value,
    });
    state.preview = data;
    renderPreview(data);
    setStatus("已预览", "ok");
    toast("字段识别完成", "success");
  } catch (error) {
    setStatus("异常", "error");
    toast(error.message, "error");
  } finally {
    setBusy(false);
  }
}

function renderPreview(data) {
  els.previewMeta.textContent = data.field_map.sheet_name;
  els.rowCount.value = data.row_count || 1;
  els.startRow.value = data.field_map.data_start_row;

  renderSheets(data.sheet_names || [], data.field_map.sheet_name);
  setMetric(0, data.row_count);
  setMetric(1, data.field_map.vehicle_columns.length);
  setMetric(2, data.field_map.header_row);
  setMetric(3, data.field_map.address_error_col || "待创建");

  const fields = [
    ["供应商", columnLabel(data.field_map.supplier_col)],
    ["发货地址", columnLabel(data.field_map.from_address_col)],
    ["收货地址", columnLabel(data.field_map.to_address_col)],
    ["距离", columnLabel(data.field_map.distance_col)],
  ];
  els.fieldMap.innerHTML = fields
    .map(([label, value]) => `<div><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`)
    .join("");

  els.vehicleCount.textContent = `${data.field_map.vehicle_columns.length} 列`;
  els.vehicleRows.innerHTML = data.field_map.vehicle_columns.length
    ? data.field_map.vehicle_columns
        .map(
          (vehicle) => `
            <tr>
              <td>${escapeHtml(vehicle.column_letter)}</td>
              <td>${escapeHtml(vehicle.header)}</td>
              <td>${escapeHtml(vehicle.web_length)}</td>
              <td>${escapeHtml((vehicle.web_requirements || []).join("、"))}</td>
            </tr>
          `,
        )
        .join("")
    : `<tr><td colspan="4" class="empty">没有匹配到车型列</td></tr>`;

  els.sampleRows.innerHTML = data.sample_rows.length
    ? data.sample_rows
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
    : `<tr><td colspan="4" class="empty">没有数据行</td></tr>`;
}

function renderSheets(sheetNames, selected) {
  const current = els.sheetName.value;
  els.sheetName.innerHTML = `<option value="">活动工作表</option>`;
  for (const name of sheetNames) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    if (name === selected || name === current) option.selected = true;
    els.sheetName.appendChild(option);
  }
}

async function runJob() {
  if (!els.excelPath.value.trim()) {
    toast("请填写 Excel 路径", "error");
    return;
  }
  setBusy(true);
  resetProgress();
  setStatus("启动中", "busy");
  try {
    const data = await apiPost("/api/run", jobForm());
    state.jobId = data.job.id;
    els.jobId.textContent = data.job.id;
    els.cancelButton.disabled = false;
    setStatus("运行中", "busy");
    startPolling();
  } catch (error) {
    setStatus("异常", "error");
    setBusy(false);
    toast(error.message, "error");
  }
}

async function cancelJob() {
  if (!state.jobId) return;
  try {
    const data = await apiPost(`/api/jobs/${state.jobId}/cancel`, {});
    renderJob(data.job);
    toast("任务已停止", "success");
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
      setBusy(false);
      els.cancelButton.disabled = true;
      setStatus(statusText(data.job.status), data.job.status === "succeeded" ? "ok" : "error");
      toast(statusText(data.job.status), data.job.status === "succeeded" ? "success" : "error");
    }
  } catch (error) {
    stopPolling();
    setBusy(false);
    setStatus("异常", "error");
    toast(error.message, "error");
  }
}

function renderJob(job) {
  const progress = job.progress || {};
  const percent = Number(progress.percent || 0);
  els.progressBar.style.width = `${percent}%`;
  els.progressText.textContent = `${percent}%`;
  els.savedRows.textContent = progress.saved_rows || 0;
  els.quoteCount.textContent = progress.quote_count || 0;
  els.failedRows.textContent = progress.failed_rows || 0;
  els.currentRow.textContent = progress.current_row || "-";
  els.resultExcel.value = job.result_excel || "";
  els.logOutput.textContent = job.stderr_tail || job.stdout_tail || job.error || "";
  els.logOutput.scrollTop = els.logOutput.scrollHeight;
  els.logMeta.textContent = statusText(job.status);
}

function resetProgress() {
  els.progressBar.style.width = "0%";
  els.progressText.textContent = "0%";
  els.savedRows.textContent = "0";
  els.quoteCount.textContent = "0";
  els.failedRows.textContent = "0";
  els.currentRow.textContent = "-";
  els.resultExcel.value = "";
  els.logOutput.textContent = "";
}

function jobForm() {
  return {
    excel: els.excelPath.value.trim(),
    sheet: els.sheetName.value,
    start_row: els.startRow.value,
    rows: els.rowCount.value,
    strategy: els.strategy.value,
    max_vehicles: els.maxVehicles.value,
    cdp_url: els.cdpUrl.value,
    refresh_before_run: els.refreshBeforeRun.checked,
    no_login_prompt: els.noLoginPrompt.checked,
  };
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

async function parseResponse(response) {
  const data = await response.json();
  if (!response.ok || data.ok === false) {
    throw new Error(data.error || `请求失败: ${response.status}`);
  }
  return data;
}

function setMetric(index, value) {
  const item = els.metrics.children[index];
  if (item) item.querySelector("strong").textContent = value ?? "-";
}

function columnLabel(index) {
  return `第 ${index} 列`;
}

function setBusy(isBusy) {
  els.previewButton.disabled = isBusy;
  els.runButton.disabled = isBusy;
}

function setStatus(text, tone) {
  els.serverStatus.textContent = text;
  els.serverStatus.style.color = tone === "error" ? "var(--red)" : tone === "busy" ? "var(--orange)" : "var(--green)";
}

function statusText(status) {
  const map = {
    queued: "排队中",
    refreshing: "刷新网页",
    running: "运行中",
    succeeded: "已完成",
    failed: "已失败",
    cancelled: "已停止",
  };
  return map[status] || status || "未知";
}

function toast(message, type = "") {
  const existing = document.querySelector(".toast");
  if (existing) existing.remove();
  const el = document.createElement("div");
  el.className = `toast ${type}`.trim();
  el.textContent = message;
  document.body.appendChild(el);
  window.setTimeout(() => el.remove(), 3200);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}
