const byId = (id) => document.getElementById(id);
const apiRoot = new URL("../", import.meta.url);
const statusLabels = {
  queued: ["等待执行", "active"],
  running: ["执行中", "active"],
  completed: ["已完成", "success"],
  error: ["执行中断", "error"],
};
const ragLabels = { paired: "配对运行", true: "开启", false: "关闭" };
const eventLabels = {
  scene_started: "初始派单",
  incident_occurred: "骑手停驶",
  report_received: "收到骑手上报",
  knowledge_retrieved: "检索本地知识",
  state_checked: "查询现场状态",
  clarification_requested: "Agent 追问",
  clarification_received: "收到澄清",
  confirmation_received: "收到交接确认",
  order_awaiting_handoff: "订单进入待交接",
  draft_submitted: "提交交接草案",
  no_feasible_handoff: "未找到可行交接方案",
  instruction_issued: "发布交接指令",
  courier_arrived: "接手骑手到场",
  receipt_received: "收到交接回执",
  receipt_rejected: "回执被拒绝",
  handoff_completed: "完成交接",
};
const queryLabels = { rider_state: "查询骑手状态", nearby_couriers: "查询周边骑手" };
const caseTitles = new Map();

const form = byId("run-form");
const caseSelect = byId("case-select");
const submitButton = byId("submit-run");
const historyList = byId("history-list");
const resultRows = byId("result-rows");
const dialog = byId("failure-dialog");

let activeRunId;
let runRequest;
let historyRequest;
let failureRequest;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function message(id, text, error = false) {
  const node = byId(id);
  if (node.textContent !== text) node.textContent = text;
  node.classList.toggle("error-text", error);
  node.hidden = !text;
}

function setBadge(node, label, tone) {
  if (node.textContent !== label) node.textContent = label;
  node.className = tone ? "badge badge-" + tone : "badge";
  return node;
}

async function request(path, { signal, ...options } = {}) {
  const timeout = AbortSignal.timeout(12000);
  let response;
  try {
    response = await fetch(new URL(path, apiRoot), {
      ...options,
      cache: "no-store",
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error(timeout.aborted ? "服务响应超时。" : "无法连接到回归服务。");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    const description = Array.isArray(detail) ? detail.map((item) => item.msg).join("；") : detail;
    throw new Error(description || "请求失败（HTTP " + response.status + "）。");
  }
  if (data === null) throw new Error("服务返回了无法读取的结果。");
  return data;
}

async function loadCases() {
  byId("retry-cases").hidden = true;
  message("form-message", "正在加载用例…");
  try {
    const cases = await request("cases");
    caseTitles.clear();
    caseSelect.replaceChildren(new Option("全部用例", ""));
    for (const testCase of cases) {
      caseTitles.set(testCase.id, testCase.title);
      caseSelect.add(new Option(testCase.title, testCase.id));
    }
    caseSelect.disabled = false;
    submitButton.disabled = false;
    message("form-message", "");
  } catch (error) {
    message("form-message", error.message, true);
    byId("retry-cases").hidden = false;
  }
}

function markActiveHistory() {
  for (const button of historyList.querySelectorAll("button")) {
    button.setAttribute("aria-current", String(button.dataset.runId === activeRunId));
  }
}

async function loadHistory() {
  historyRequest?.abort();
  historyRequest = new AbortController();
  const { signal } = historyRequest;
  const refresh = byId("refresh-history");
  refresh.disabled = true;
  try {
    const history = await request("runs?limit=12", { signal });
    if (signal.aborted) return;
    historyList.replaceChildren();
    for (const run of history) {
      const button = element("button", undefined, "history-entry");
      button.type = "button";
      button.dataset.runId = run.id;
      const summary = element("span");
      const time = element("time", run.created_at.replace("T", " ").slice(0, 16));
      time.dateTime = run.created_at;
      const identity = element("small");
      identity.append(element("code", run.id.slice(0, 8)), " · 计划 " + run.total + " 条");
      summary.append(time, identity);
      const badge = setBadge(element("span"), ...(statusLabels[run.status] ?? [run.status]));
      button.append(summary, badge);
      button.addEventListener("click", () => {
        watchRun(run.id);
        byId("results-title").scrollIntoView({ block: "nearest" });
      });
      const item = element("li");
      item.append(button);
      historyList.append(item);
    }
    markActiveHistory();
    message("history-message", history.length ? "" : "暂无历史运行。");
  } catch (error) {
    if (!signal.aborted) message("history-message", error.message, true);
  } finally {
    if (!signal.aborted) refresh.disabled = false;
  }
}

function renderRows(run) {
  const rows = run.results;
  if (rows.length === resultRows.childElementCount) return;
  const tableRows = rows.map((row) => {
    const title = caseTitles.get(row.case) ?? row.case;
    const tr = element("tr");
    const verdict = element("td");
    verdict.append(setBadge(element("span"), row.correct ? "通过" : "失败", row.correct ? "success" : "error"));
    const failure = element("td", row.correct ? "—" : row.failures[0]);
    if (!row.correct) {
      const open = element("button", "查看详情", "text-button");
      open.type = "button";
      open.setAttribute("aria-label", "查看详情 · " + title + " · RAG " + ragLabels[row.rag]);
      open.addEventListener("click", () => showFailure(run.id, row, title));
      failure.append(open);
    }
    tr.append(
      element("td", title),
      element("td", ragLabels[row.rag]),
      verdict,
      element("td", row.elapsed_ms + " ms"),
      failure,
    );
    return tr;
  });
  resultRows.replaceChildren(...tableRows);
}

function showRunError(text, retry = false) {
  byId("run-error").hidden = !text;
  byId("run-error-text").textContent = text;
  byId("retry-run").hidden = !retry;
}

function renderRun(run) {
  setBadge(byId("run-status"), ...(statusLabels[run.status] ?? [run.status]));
  const config = run.config;
  if (config) {
    const mode = config.mode === "model" ? "豆包" : "离线规则";
    const seed = config.seed == null ? "固定场景" : "种子 " + config.seed;
    const receipt = config.drop_receipt ? " · 模拟丢失回执" : "";
    byId("run-config").textContent = mode + " · RAG " + ragLabels[config.rag ?? "paired"] + " · " + seed + receipt;
  }
  const completed = run.results.length;
  const passed = run.results.filter((row) => row.correct).length;
  byId("completed-count").textContent = completed + " / " + run.total;
  byId("passed-count").textContent = passed;
  byId("failed-count").textContent = completed - passed;
  const progress = byId("run-progress");
  progress.max = run.total || 1;
  progress.value = completed;
  progress.hidden = false;
  renderRows(run);
  byId("results-table").hidden = completed === 0;
  byId("result-empty").hidden = completed > 0;

  if (completed === 0) {
    const empty = byId("result-empty");
    const active = run.status === "queued" || run.status === "running";
    empty.firstElementChild.textContent = active ? "等待用例结果" : "本次运行暂无用例结果";
    empty.lastElementChild.textContent = active ? "结果会在每条用例执行完毕后显示。" : "";
  }
  showRunError(run.error ?? "");
}

async function pollRun(id, signal) {
  if (signal.aborted) return;
  try {
    const run = await request("runs/" + encodeURIComponent(id), { signal });
    if (signal.aborted) return;
    renderRun(run);
    if (run.status === "queued" || run.status === "running") {
      window.setTimeout(() => pollRun(id, signal), 800);
    } else {
      void loadHistory();
    }
  } catch (error) {
    if (signal.aborted) return;
    setBadge(byId("run-status"), "查询失败", "error");
    if (!resultRows.childElementCount) {
      const empty = byId("result-empty");
      empty.firstElementChild.textContent = "暂时无法读取运行结果";
      empty.lastElementChild.textContent = "";
    }
    showRunError(error.message, true);
  }
}

function watchRun(id, queued) {
  runRequest?.abort();
  runRequest = new AbortController();
  activeRunId = id;
  markActiveHistory();
  byId("run-meta").hidden = false;
  byId("run-id").textContent = id;
  byId("run-config").textContent = "";
  resultRows.replaceChildren();
  if (queued) {
    renderRun({ ...queued, results: [] });
  } else {
    setBadge(byId("run-status"), "读取中", "active");
    for (const name of ["completed-count", "passed-count", "failed-count"]) byId(name).textContent = "—";
    byId("run-progress").hidden = true;
    byId("results-table").hidden = true;
    const empty = byId("result-empty");
    empty.hidden = false;
    empty.firstElementChild.textContent = "正在读取运行结果";
    empty.lastElementChild.textContent = "";
    showRunError("");
  }
  void pollRun(id, runRequest.signal);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submitButton.disabled) return;
  const fields = new FormData(form);
  const config = {
    case_ids: fields.get("case_id") ? [fields.get("case_id")] : [],
    mode: fields.get("mode"),
    rag: fields.get("rag") === "paired" ? null : fields.get("rag") === "true",
    seed: fields.get("seed") === "" ? null : Number(fields.get("seed")),
    drop_receipt: fields.has("drop_receipt"),
  };
  submitButton.disabled = true;
  message("form-message", "正在提交运行…");
  try {
    const queued = await request("runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    });
    message("form-message", "");
    watchRun(queued.id, { ...queued, config });
  } catch (error) {
    message("form-message", error.message, true);
  } finally {
    submitButton.disabled = false;
  }
});

function describeEvent(event, couriers) {
  if (event.instruction) {
    const { order_id, from_courier_id, to_courier_id } = event.instruction;
    const source = couriers?.[from_courier_id]?.name ?? from_courier_id;
    const target = couriers?.[to_courier_id]?.name ?? to_courier_id;
    return "订单 " + order_id + " 由" + source + "交给" + target + "。";
  }
  if (event.kind === "confirmation_received") {
    return "订单 " + event.order_id + (event.can_handoff ? " 可以交接。" : " 无法交接。");
  }
  return event.text ?? event.question ?? event.reason ?? "";
}

function renderTimeline(events, failureRow, couriers) {
  if (!Array.isArray(events) || !events.length) {
    message("failure-message", "该次运行没有可显示的事件。");
    return;
  }
  const list = byId("timeline-events");
  const locate = byId("locate-failure");
  const hasFailure = Number.isInteger(failureRow) && failureRow >= 0 && failureRow < events.length;
  let selected;

  function selectEvent(index) {
    const event = events[index];
    const { button, label, time } = entries[index];
    selected?.removeAttribute("aria-current");
    selected = button;
    selected.setAttribute("aria-current", "step");
    byId("selected-event-time").textContent = time;
    byId("selected-event-title").textContent = label;
    const description = describeEvent(event, couriers);
    const summary = byId("selected-event-description");
    summary.textContent = description;
    summary.hidden = !description;
    byId("failure-event").textContent = JSON.stringify(event, null, 2);
  }

  function centerSelected() {
    const row = selected.parentElement;
    list.scrollTop = row.offsetTop - (list.clientHeight - row.offsetHeight) / 2;
  }

  const entries = events.map((event, index) => {
    const isFailure = hasFailure && index === failureRow;
    const row = element("li", undefined, isFailure ? "timeline-entry is-failure" : "timeline-entry");
    const button = element("button", undefined, "timeline-button");
    button.type = "button";
    button.setAttribute("aria-controls", "event-detail");
    const label = queryLabels[event.tool] ?? eventLabels[event.kind] ?? event.kind;
    const time = Number.isFinite(event.t_s) ? "第 " + event.t_s + " 秒" : "时间未知";
    button.append(element("span", time, "event-time"), element("span", label, "timeline-label"));
    if (isFailure) button.append(element("span", "失败定位", "badge badge-error"));
    button.addEventListener("click", () => selectEvent(index));
    row.append(button);
    return { row, button, label, time };
  });

  list.replaceChildren(...entries.map(({ row }) => row));
  locate.hidden = !hasFailure;
  locate.onclick = hasFailure ? () => {
    selectEvent(failureRow);
    centerSelected();
    selected.focus({ preventScroll: true });
  } : null;
  message("failure-message", hasFailure ? "" : "本次断言没有记录具体的失败位置。");
  byId("failure-timeline").hidden = false;
  selectEvent(hasFailure ? failureRow : 0);
  centerSelected();
}

async function showFailure(runId, row, title) {
  failureRequest?.abort();
  failureRequest = new AbortController();
  const { signal } = failureRequest;
  byId("failure-title").textContent = title + " · 失败详情";
  byId("failure-meta").textContent = "RAG " + ragLabels[row.rag] + " · " + row.elapsed_ms + " ms";
  byId("failure-reasons").replaceChildren(...row.failures.map((reason) => element("li", reason)));
  byId("failure-timeline").hidden = true;
  byId("event-json").open = false;
  const locate = byId("locate-failure");
  locate.hidden = true;
  locate.onclick = null;
  message("failure-message", "正在加载事件…");
  dialog.showModal();
  dialog.scrollTop = 0;

  try {
    const path = "runs/" + encodeURIComponent(runId) + "/cases/" + encodeURIComponent(row.case) + "?rag=" + row.rag;
    const result = await request(path, { signal });
    if (signal.aborted) return;
    renderTimeline(result.report?.timeline, result.failure_row, result.report?.couriers);
  } catch (error) {
    if (!signal.aborted) message("failure-message", error.message, true);
  }
}

dialog.addEventListener("close", () => failureRequest?.abort());
byId("refresh-history").addEventListener("click", loadHistory);
byId("retry-cases").addEventListener("click", loadCases);
byId("retry-run").addEventListener("click", () => {
  setBadge(byId("run-status"), "读取中", "active");
  showRunError("");
  void pollRun(activeRunId, runRequest.signal);
});

void loadCases().then(loadHistory);
