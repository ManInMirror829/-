const state = {
  printers: [],
  lastCollect: {},
  filter: "all",
  floor: "",
  query: ""
};

const noteTimers = new Map();
const statusText = { ok: "正常", warning: "偏低", critical: "严重", unknown: "未知" };
const modelNoisePatterns = [
  /\s*(?:Please configure the password|请配置密码|請配置密碼)\s*[>＞]+.*$/i,
  /\s*(?:Login|登录|登入)\s*$/i
];

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  }[ch]));
}

function pctText(value) {
  if (value === null || value === undefined) return "未知";
  const num = Number(value);
  return `${num.toFixed(num % 1 ? 1 : 0)}%`;
}

function printerFloor(printer) {
  const parts = String(printer.ip || "").split(".");
  return parts.length >= 3 && parts[0] === "10" && parts[1] === "90" ? parts[2] : "";
}

function cleanText(text) {
  let value = String(text || "").replace(/\s+/g, " ").trim();
  modelNoisePatterns.forEach(pattern => {
    value = value.replace(pattern, "").trim();
  });
  return value;
}

function likelyModel(printer) {
  const text = cleanText([
    printer.model,
    printer.description,
    printer.hostname,
    ...(printer.supplies || []).map(s => s.name)
  ].join(" "));
  const match = text.match(/\b(?:e-STUDIO|DCP|MFC|HL|ADS|PT|QL|TD|MFC-J|LaserJet|OfficeJet|DeskJet|ENVY|PIXMA|LBP|MF|MFC|ET|L|WF|SC|P|M)\s*[-A-Z0-9]{3,}\b/i);
  return cleanText(match ? match[0] : printer.model || printer.description || "");
}

function displayModel(printer) {
  const model = cleanText(printer.model);
  const description = cleanText(printer.description);
  const pid = description.match(/\bPID\s*:\s*([^,\r\n]+)/i);
  if (pid && isGenericModel(model)) return cleanText(pid[1]);
  if (isGenericModel(model) && cleanText(printer.brand).toLowerCase().includes("hp")) return "HP 打印机";
  return model || description || "未识别型号";
}

function isGenericModel(model) {
  const lower = cleanText(model).toLowerCase();
  return !lower || lower.includes("ethernet multi-environment") || (lower.includes("nc-") && lower.includes("firmware"));
}

function driverSupportUrl(printer) {
  const brand = cleanText(printer.brand).toLowerCase();
  const model = likelyModel(printer);
  const query = encodeURIComponent(model || cleanText(`${printer.brand || ""} printer`));

  if (brand.includes("brother")) {
    return "https://support.brother.com/g/b/productsearch.aspx?c=cn&lang=zh&content=dl";
  }
  if (brand === "hp" || brand.includes("hewlett")) {
    return "https://support.hp.com/cn-zh/drivers";
  }
  if (brand.includes("canon")) {
    return "https://www.canon.com.cn/support/";
  }
  if (brand.includes("epson")) {
    return "https://www.epson.com.cn/services/supportproduct.html";
  }
  if (brand.includes("ricoh")) {
    return "https://www.ricoh.com.cn/support/";
  }
  if (brand.includes("kyocera")) {
    return "https://www.kyoceradocumentsolutions.com.cn/support/";
  }
  if (brand.includes("pantum") || brand.includes("奔图")) {
    return "https://www.pantum.cn/support/download/";
  }
  if (brand.includes("toshiba") || brand.includes("东芝") || model.toLowerCase().includes("e-studio")) {
    if (/e-STUDIO\s*5015AC/i.test(model)) {
      return "https://www.toshibatec.co.jp/support/download/es2515AC-5015AC/";
    }
    const toshibaQuery = encodeURIComponent(model || "e-STUDIO");
    return `https://www.toshibatec.eu/support/drivers/SearchDriver?searchString=${toshibaQuery}`;
  }
  return `https://cn.bing.com/search?q=${query}%20%E5%AE%98%E7%BD%91%20%E9%A9%B1%E5%8A%A8%E4%B8%8B%E8%BD%BD`;
}

function isInkOrTonerSupply(supply) {
  const name = String(supply.name || "").toLowerCase();
  const include = ["toner", "ink", "cartridge", "墨粉", "墨盒", "碳粉"];
  const exclude = ["drum", "unit", "absorber", "waste", "maintenance", "硒鼓", "感光鼓", "废粉"];
  const hpCartridgeCode = /\b[a-z]{1,3}\d{2,5}[a-z]\b/i.test(supply.name || "");
  return (include.some(word => name.includes(word)) || hpCartridgeCode) && !exclude.some(word => name.includes(word));
}

function displayStatus(supply) {
  if (isHpUnknownZeroLevel(supply)) return "unknown";
  return supply.status || "unknown";
}

function displayPercentage(supply) {
  return isHpUnknownZeroLevel(supply) ? null : supply.percentage;
}

function isHpUnknownZeroLevel(supply) {
  return isInkOrTonerSupply(supply)
    && Number(supply.percentage) === 0
    && Number(supply.capacity) === 100
    && Number(supply.current_level) === 0
    && /\b[a-z]{1,3}\d{2,5}[a-z]\b/i.test(supply.name || "");
}

function hasLowSupply(printer) {
  return (printer.supplies || []).some(s => {
    const status = displayStatus(s);
    return isInkOrTonerSupply(s) && (status === "warning" || status === "critical");
  });
}

function hasUnknownSupply(printer) {
  return (printer.supplies || []).some(s => isInkOrTonerSupply(s) && displayStatus(s) === "unknown");
}

function worstSupplyStatus(printer) {
  const supplies = (printer.supplies || []).filter(isInkOrTonerSupply);
  if (supplies.some(s => displayStatus(s) === "critical")) return 0;
  if (supplies.some(s => displayStatus(s) === "warning")) return 1;
  return 2;
}

function ipSortValue(ip) {
  return String(ip || "").split(".").reduce((sum, part) => (sum * 256) + (Number(part) || 0), 0);
}

function visiblePrinters() {
  const query = state.query.trim().toLowerCase();
  return [...state.printers]
    .filter(printer => {
      if (printer.status !== "online") return false;
      if (state.floor && printerFloor(printer) !== state.floor) return false;
      if (state.filter === "low" && !hasLowSupply(printer)) return false;
      if (state.filter === "unknown" && !hasUnknownSupply(printer)) return false;
      if (!query) return true;
      const haystack = [
        printer.ip,
        printer.hostname,
        printer.brand,
        printer.model,
        printer.description,
        printer.note,
        printer.last_error,
        ...(printer.supplies || []).map(s => s.name)
      ].join(" ").toLowerCase();
      return haystack.includes(query);
    })
    .sort((a, b) => {
      const statusDiff = worstSupplyStatus(a) - worstSupplyStatus(b);
      if (statusDiff !== 0) return statusDiff;
      return ipSortValue(a.ip) - ipSortValue(b.ip);
    });
}

function render(data) {
  state.printers = (data.printers || []).filter(printer => printer.status === "online");
  state.lastCollect = data.last_collect || {};
  renderSummary();
  renderList();
}

function renderSummary() {
  const printers = visiblePrinters();
  const low = printers.filter(hasLowSupply).length;
  const unknown = printers.filter(hasUnknownSupply).length;

  document.getElementById("mPrinters").textContent = printers.length;
  document.getElementById("mOnline").textContent = printers.length;
  document.getElementById("mLow").textContent = low;
  document.getElementById("mUnknown").textContent = unknown;

  const last = state.lastCollect;
  document.getElementById("subtitle").textContent = last.running
    ? "正在采集，请稍候..."
    : `最近采集：${last.time || "尚未执行"}`;

  const result = last.result || {};
  const scanned = result.total ?? printers.length;
  document.getElementById("scanScope").textContent = state.floor ? `${state.floor} 楼` : "全部楼层";
  document.getElementById("scanMeta").textContent = last.running
    ? "正在采集，请稍候..."
    : `当前显示 ${printers.length} 台；本次处理 ${scanned} 个地址，成功 ${result.ok ?? printers.length}，失败 ${result.failed ?? 0}`;
}

function renderList() {
  const printers = visiblePrinters();
  const content = document.getElementById("content");
  document.getElementById("listHint").textContent = `当前显示 ${printers.length} 台在线设备，离线设备已隐藏。`;
  renderSummary();

  if (!state.printers.length) {
    content.innerHTML = `<div class="empty">还没有在线打印机。请先输入 IP 添加打印机，或选择楼层后点击“扫描当前楼层”。</div>`;
    return;
  }
  if (!printers.length) {
    content.innerHTML = `<div class="empty">没有符合当前筛选条件的在线设备。</div>`;
    return;
  }

  content.innerHTML = `<div class="device-list">${printers.map(renderDevice).join("")}</div>`;
  bindNoteInputs();
}

function renderDevice(printer) {
  const model = displayModel(printer);
  const floor = printerFloor(printer);
  const driverUrl = driverSupportUrl(printer);
  return `<article class="device">
    <div class="device-main">
      <div class="device-title">
        <span class="status online">在线</span>
        ${floor ? `<span class="status neutral">${floor} 楼</span>` : ""}
        ${hasLowSupply(printer) ? `<span class="status offline">低余量</span>` : ""}
        ${hasUnknownSupply(printer) ? `<span class="status neutral">未知</span>` : ""}
      </div>
      <div class="ip">${escapeHtml(printer.ip)}</div>
      <div class="name">${escapeHtml(printer.hostname || "未读取到设备名")}</div>
      <label class="note-box">
        <span>备注</span>
        <input class="note-input" data-ip="${escapeHtml(printer.ip)}" value="${escapeHtml(printer.note || "")}" placeholder="例如：财务室、前台、仓库">
      </label>
    </div>
    <div class="model">
      <strong>${escapeHtml(printer.brand || "未知品牌")}</strong>
      <div>${escapeHtml(model)}</div>
    </div>
    <div>${renderSupplies(printer.supplies || [])}</div>
    <div class="meta-stack">
      <div>
        <div class="meta-label">更新时间</div>
        <div class="meta-value">${escapeHtml(printer.updated_at || "-")}</div>
      </div>
      <div>
        <div class="meta-label">错误信息</div>
        <div class="error-text">${escapeHtml(printer.last_error || "-")}</div>
      </div>
      <a class="driver-link" href="${escapeHtml(driverUrl)}" target="_blank" rel="noopener noreferrer">安装驱动</a>
    </div>
  </article>`;
}

function renderSupplies(supplies) {
  if (!supplies.length) return `<span class="muted">未读取到耗材信息</span>`;
  return `<div class="supplies">${supplies.map(s => {
    const value = displayPercentage(s);
    const width = value === null || value === undefined ? 100 : Math.max(0, Math.min(100, value));
    const status = displayStatus(s);
    const counted = isInkOrTonerSupply(s);
    return `<div class="supply">
      <div class="supply-top">
        <span class="supply-name">${escapeHtml(s.name)}</span>
        <span class="supply-value">${pctText(value)}</span>
      </div>
      <div class="muted">${statusText[status] || status}${counted ? "" : " / 不计入墨粉统计"}</div>
      <div class="bar"><div class="fill ${status}" style="width:${width}%"></div></div>
    </div>`;
  }).join("")}</div>`;
}

function bindNoteInputs() {
  document.querySelectorAll(".note-input").forEach(input => {
    input.addEventListener("input", () => {
      const ip = input.dataset.ip;
      const note = input.value;
      if (!ip) return;
      clearTimeout(noteTimers.get(ip));
      noteTimers.set(ip, setTimeout(() => saveNote(ip, note), 500));
    });
  });
}

async function saveNote(ip, note) {
  await fetch("/api/note", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ip, note })
  });
}

async function addPrinter(event) {
  event.preventDefault();
  const input = document.getElementById("addIpInput");
  const hint = document.getElementById("addHint");
  const ip = input.value.trim();
  if (!ip) {
    hint.textContent = "请输入打印机 IP。";
    return;
  }
  hint.textContent = `正在添加并采集 ${ip}...`;
  const res = await fetch("/api/add-printer", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ip })
  });
  const data = await res.json();
  if (data.ok) {
    hint.textContent = data.result && data.result.ok
      ? `${ip} 已添加并采集成功。`
      : `${ip} 已添加，但当前未在线或采集失败。`;
    input.value = "";
    await load();
  } else {
    hint.textContent = `添加失败：${data.error || "未知错误"}`;
  }
}

async function load() {
  const res = await fetch("/api/printers");
  render(await res.json());
}

async function collect() {
  const btn = document.getElementById("collectBtn");
  btn.disabled = true;
  await fetch("/api/collect", { method: "POST" });
  pollCollect(btn);
}

async function scanCurrentFloor() {
  const btn = document.getElementById("scanFloorBtn");
  const hint = document.getElementById("floorHint");
  if (!state.floor) {
    hint.textContent = "请先选择一个具体楼层，再扫描该楼层。";
    return;
  }
  btn.disabled = true;
  hint.textContent = `正在扫描 ${state.floor} 楼 10.90.${state.floor}.*，请稍候...`;
  await fetch(`/api/scan-floor?floor=${encodeURIComponent(state.floor)}`, { method: "POST" });
  pollCollect(btn);
}

function pollCollect(btn) {
  let tries = 0;
  const timer = setInterval(async () => {
    const res = await fetch("/api/printers");
    const data = await res.json();
    render(data);
    tries++;
    if (!data.last_collect.running || tries > 120) {
      clearInterval(timer);
      btn.disabled = false;
      document.getElementById("floorHint").textContent = state.floor
        ? `当前筛选：${state.floor} 楼。扫描当前楼层可继续发现新打印机。`
        : "当前筛选：全部楼层。请先选择具体楼层后再扫描。";
    }
  }, 1500);
}

document.getElementById("refreshBtn").addEventListener("click", load);
document.getElementById("collectBtn").addEventListener("click", collect);
document.getElementById("scanFloorBtn").addEventListener("click", scanCurrentFloor);
document.getElementById("addPrinterForm").addEventListener("submit", addPrinter);
document.getElementById("searchInput").addEventListener("input", event => {
  state.query = event.target.value;
  renderList();
});

document.querySelectorAll("[data-floor]").forEach(button => {
  button.addEventListener("click", () => {
    document.querySelectorAll("[data-floor]").forEach(item => item.classList.remove("active"));
    button.classList.add("active");
    state.floor = button.dataset.floor || "";
    document.getElementById("floorHint").textContent = state.floor
      ? `当前筛选：${state.floor} 楼。点击顶部“扫描当前楼层”会遍历 10.90.${state.floor}.*。`
      : "当前筛选：全部楼层。请选择具体楼层后再扫描。";
    renderList();
  });
});

document.querySelectorAll("[data-filter]").forEach(button => {
  button.addEventListener("click", () => {
    document.querySelectorAll("[data-filter]").forEach(item => item.classList.remove("active"));
    button.classList.add("active");
    state.filter = button.dataset.filter;
    renderList();
  });
});

load();
setInterval(load, 30000);
