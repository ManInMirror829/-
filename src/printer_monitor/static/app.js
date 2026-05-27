const state = {
  printers: [],
  lastCollect: {},
  floors: [],
  village: "",
  filter: "all",
  floor: "",
  query: ""
};

const noteTimers = new Map();
const statusText = { ok: "正常", warning: "偏低", critical: "严重", unknown: "未知" };
const driverPackages = [
  { pattern: /toshiba|东芝|e-?studio\s*5015ac/i, file: "TOSHIBA e-STUDIO5015AC" },
  { pattern: /dcp\s*-?\s*7180dn/i, file: "DCP-7180DN.EXE" },
  { pattern: /docucentre\s*sc2022|sc2022/i, file: "FUJI XEROX DocuCentre SC2022.exe" },
  { pattern: /apeos\s*c2450\s*s|c2450\s*s/i, file: "FUJIFILM Apeos C2450 S.exe" },
  { pattern: /hl\s*-?\s*2560dn/i, file: "HL-2560DN.EXE" },
  { pattern: /konica\s*minolta\s*205i|bizhub\s*205i|\b205i\b/i, file: "KONICA MINOLTA 205i" },
  { pattern: /color\s*laser\s*mfp\s*179fnw|179fnw|179|117[ax]|118[ax]|w207[0-3][ax]/i, file: "HP Color Laser MFP 179fnw.exe" },
  { pattern: /color\s*laserjet\s*m254dw|m254dw|cf50[0-3][ax]/i, file: "HP Color LaserJet M254dw.exe" },
  { pattern: /color\s*laserjet\s*mfp\s*m180n|m180n|cf51[0-3][ax]/i, file: "HP Color LaserJet MFP M180n.exe" },
  { pattern: /color\s*laserjet\s*pro\s*mfp\s*m479fdw|m479fdw|m479|414[ax]|415[ax]|w202[0-3][ax]/i, file: "HP Color LaserJet Pro MFP M479fdw.exe" },
  { pattern: /laserjet\s*pro\s*4004dn|4004dn|w1510[ax]|151a/i, file: "HP LaserJet Pro 4004dn.exe" },
  { pattern: /laserjet\s*pro\s*m305dn|m305dn|cf259[ax]|59a/i, file: "HP LaserJet Pro M305dn.exe" },
  { pattern: /laserjet\s*pro\s*m404dn|m404dn|cf276[ax]|cf258[ax]|76a|58a/i, file: "HP LaserJet Pro M404dn.exe" },
  { pattern: /mfc\s*-?\s*j3940dw/i, file: "MFC-J3940DW.EXE" }
];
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
  const ip = String(printer.ip || "");
  const matched = state.floors.find(floor => ipInCidr(ip, floor.network));
  if (matched) return matched.floor;

  const parts = String(printer.ip || "").split(".");
  if (parts.length >= 3 && parts[0] === "10" && parts[1] === "90") return `west-${parts[2]}`;
  if (parts.length >= 3 && parts[0] === "10" && parts[1] === "100") return `east-${parts[2]}`;
  if (parts.length >= 3 && parts[0] === "10" && parts[1] === "80") {
    const displayLevel = { "12": "15", "13": "16", "14": "17", "15": "19", "17": "21" }[parts[2]] || parts[2];
    return `center-${parts[2]}-${displayLevel}`;
  }
  return "";
}

function ipInCidr(ip, cidr) {
  const [network, bitsText = "32"] = String(cidr || "").split("/");
  const ipNum = ipToNumber(ip);
  const networkNum = ipToNumber(network);
  const bits = Number(bitsText);
  if (ipNum === null || networkNum === null || !Number.isInteger(bits) || bits < 0 || bits > 32) return false;
  const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
  return (ipNum & mask) === (networkNum & mask);
}

function ipToNumber(ip) {
  const parts = String(ip || "").split(".").map(Number);
  if (parts.length !== 4 || parts.some(part => !Number.isInteger(part) || part < 0 || part > 255)) return null;
  return parts.reduce((sum, part) => ((sum << 8) + part) >>> 0, 0);
}

function floorLabel(floorKey) {
  const matched = state.floors.find(floor => floor.floor === floorKey);
  return matched ? matched.label : floorKey;
}

function floorNetworkText(floorKey) {
  const matched = state.floors.find(floor => floor.floor === floorKey);
  return matched ? matched.network.replace(".0/24", ".*") : "";
}

function printerVillage(printer) {
  const key = printerFloor(printer);
  const matched = state.floors.find(floor => floor.floor === key);
  return matched ? matched.village : "";
}

function villageOptions() {
  return [...new Set(state.floors.map(floor => floor.village).filter(Boolean))];
}

function selectedScopeLabel() {
  if (state.floor) return floorLabel(state.floor);
  if (state.village) return state.village;
  return "全部区域";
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

function driverPackage(printer) {
  const text = cleanText([
    printer.brand,
    printer.model,
    printer.description,
    printer.hostname,
    printer.note,
    ...(printer.supplies || []).map(s => s.name)
  ].join(" "));
  return driverPackages.find(item => item.pattern.test(text)) || null;
}

function driverDownloadUrl(fileName) {
  return `/drivers/${encodeURIComponent(fileName)}`;
}

function isInkOrTonerSupply(supply) {
  const name = String(supply.name || "").toLowerCase();
  const include = ["toner", "ink", "cartridge", "墨粉", "墨盒", "碳粉"];
  const exclude = ["drum", "unit", "absorber", "waste", "maintenance", "硒鼓", "感光鼓", "废粉"];
  const hpCartridgeCode = /\b[a-z]{1,3}\d{2,5}[a-z]\b/i.test(supply.name || "");
  return (include.some(word => name.includes(word)) || hpCartridgeCode) && !exclude.some(word => name.includes(word));
}

function displayStatus(supply) {
  if (isHpCriticalZeroLevel(supply)) return "critical";
  return supply.status || "unknown";
}

function displayPercentage(supply) {
  return isHpCriticalZeroLevel(supply) ? 0 : supply.percentage;
}

function isHpCriticalZeroLevel(supply) {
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
      if (state.village && printerVillage(printer) !== state.village) return false;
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
  document.getElementById("scanScope").textContent = selectedScopeLabel();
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
  const label = floor ? floorLabel(floor) : "";
  const driver = driverPackage(printer);
  const driverUrl = driver ? driverDownloadUrl(driver.file) : "";
  return `<article class="device">
    <div class="device-main">
      <div class="device-title">
        <span class="status online">在线</span>
        ${label ? `<span class="status neutral">${escapeHtml(label)}</span>` : ""}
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
      ${driver
        ? `<a class="driver-link" href="${escapeHtml(driverUrl)}">下载驱动</a>`
        : `<span class="driver-link disabled">未匹配驱动</span>`}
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

async function loadConfig() {
  const res = await fetch("/api/config");
  const data = await res.json();
  state.floors = data.floors || [];
  renderFloorFilters();
}

function renderFloorFilters() {
  const villageContainer = document.getElementById("villageFilters");
  villageContainer.innerHTML = [
    `<button class="chip active" type="button" data-village="">全部区域</button>`,
    ...villageOptions().map(village => `<button class="chip" type="button" data-village="${escapeHtml(village)}">${escapeHtml(village)}</button>`)
  ].join("");
  bindVillageFilters();
  renderLevelFilters();
}

function renderLevelFilters() {
  const container = document.getElementById("floorFilters");
  const floors = state.village ? state.floors.filter(floor => floor.village === state.village) : state.floors;
  container.innerHTML = [
    `<button class="chip active" type="button" data-floor="">全部楼层</button>`,
    ...floors.map(floor => {
      const network = String(floor.network || "").replace(".0/24", ".*");
      return `<button class="chip" type="button" data-floor="${escapeHtml(floor.floor)}">${escapeHtml(floor.level)} 楼 <span>${escapeHtml(network)}</span></button>`;
    })
  ].join("");
  bindFloorFilters();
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
    hint.textContent = state.village
      ? `当前已选择${state.village}，请再选择一个具体楼层后扫描。`
      : "请先选择工作区域和具体楼层，再扫描该楼层。";
    return;
  }
  btn.disabled = true;
  hint.textContent = `正在扫描 ${floorLabel(state.floor)} ${floorNetworkText(state.floor)}，请稍候...`;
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
        ? `当前筛选：${floorLabel(state.floor)}。扫描当前楼层可继续发现新打印机。`
        : `当前筛选：${selectedScopeLabel()}。请先选择具体楼层后再扫描。`;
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

function bindVillageFilters() {
  document.querySelectorAll("[data-village]").forEach(button => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-village]").forEach(item => item.classList.remove("active"));
      button.classList.add("active");
      state.village = button.dataset.village || "";
      state.floor = "";
      renderLevelFilters();
      document.getElementById("floorHint").textContent = state.village
        ? `当前筛选：${state.village}。请选择楼层后可扫描该楼层。`
        : "当前筛选：全部区域。请选择工作区域和楼层后再扫描。";
      renderList();
    });
  });
}

function bindFloorFilters() {
  document.querySelectorAll("[data-floor]").forEach(button => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-floor]").forEach(item => item.classList.remove("active"));
      button.classList.add("active");
      state.floor = button.dataset.floor || "";
      document.getElementById("floorHint").textContent = state.floor
        ? `当前筛选：${floorLabel(state.floor)}。点击顶部“扫描当前楼层”会遍历 ${floorNetworkText(state.floor)}。`
        : `当前筛选：${selectedScopeLabel()}。请选择具体楼层后再扫描。`;
      renderList();
    });
  });
}

document.querySelectorAll("[data-filter]").forEach(button => {
  button.addEventListener("click", () => {
    document.querySelectorAll("[data-filter]").forEach(item => item.classList.remove("active"));
    button.classList.add("active");
    state.filter = button.dataset.filter;
    renderList();
  });
});

loadConfig().then(load);
setInterval(load, 30000);
