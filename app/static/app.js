/* Offline Control-Room Frontend with Zero-CDN Pure SVG Auto-Charting */

const state = {
  taskType: "sql",
  activePresetId: null,
  presets: [],
  ddrSamples: [],
};

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderSvgChart(chart) {
  if (!chart || !chart.labels || !chart.series || chart.series.length === 0) {
    return "";
  }
  const labels = chart.labels;
  const primary = chart.series[0];
  const vals = primary.values.map((v) => Number(v) || 0);
  const maxVal = Math.max(...vals, 1e-6);

  const W = 540;
  const H = 195;
  const padL = 54;
  const padR = 18;
  const padT = 18;
  const padB = 46;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  let shapes = "";
  if (chart.chart_type === "line" && vals.length > 1) {
    const pts = vals.map((v, i) => {
      const x = padL + (i / (vals.length - 1)) * plotW;
      const y = padT + plotH - (v / maxVal) * plotH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    shapes += `<polyline fill="none" stroke="#38bdf8" stroke-width="2.5" points="${pts.join(" ")}" />`;
    vals.forEach((v, i) => {
      const x = padL + (i / (vals.length - 1)) * plotW;
      const y = padT + plotH - (v / maxVal) * plotH;
      shapes += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.6" fill="#10b981"><title>${escapeHtml(labels[i])}: ${v}</title></circle>`;
    });
  } else {
    const slotW = plotW / Math.max(1, vals.length);
    const barW = Math.max(10, Math.min(44, slotW * 0.62));
    vals.forEach((v, i) => {
      const h = Math.max(2, (v / maxVal) * plotH);
      const x = padL + i * slotW + (slotW - barW) / 2;
      const y = padT + plotH - h;
      shapes += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="#0ea5e9"><title>${escapeHtml(labels[i])}: ${v}</title></rect>`;
    });
  }

  // X-axis labels (thin out if >8)
  const step = Math.max(1, Math.ceil(labels.length / 7));
  let xTicks = "";
  labels.forEach((lbl, i) => {
    if (i % step !== 0 && i !== labels.length - 1) return;
    const x =
      chart.chart_type === "line" && labels.length > 1
        ? padL + (i / (labels.length - 1)) * plotW
        : padL + (i + 0.5) * (plotW / Math.max(1, labels.length));
    const shortLbl = lbl.length > 11 ? lbl.slice(0, 10) + "…" : lbl;
    xTicks += `<text x="${x.toFixed(1)}" y="${H - 16}" fill="#8fa3bc" font-size="10" text-anchor="middle">${escapeHtml(shortLbl)}</text>`;
  });

  // Y-axis ticks (0, 50%, 100%)
  const fmtY = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : n.toFixed(n < 2 ? 3 : 1));
  const yTicks = [0, 0.5, 1.0]
    .map((frac) => {
      const y = padT + plotH - frac * plotH;
      const val = frac * maxVal;
      return `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#1e2d3d" stroke-dasharray="3,3" />
        <text x="${padL - 6}" y="${(y + 3).toFixed(1)}" fill="#8fa3bc" font-size="10" text-anchor="end">${fmtY(val)}</text>
      `;
    })
    .join("");

  return `
    <div class="chart-box">
      <div class="chart-caption">Auto-Plot: ${escapeHtml(primary.name)} by ${escapeHtml(chart.x_label)}</div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="195" role="img" aria-label="Verified DuckDB result chart">
        ${yTicks}
        ${shapes}
        ${xTicks}
      </svg>
    </div>
  `;
}

function renderDataTable(columns, rows) {
  if (!columns || columns.length === 0 || !rows || rows.length === 0) {
    return "";
  }
  const head = columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const body = rows
    .slice(0, 50)
    .map((r) => `<tr>${r.map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`)
    .join("");
  return `
    <div class="table-wrap">
      <table class="data-table">
        <thead><tr>${head}</tr></thead>
        <tbody>${body}</tbody>
      </table>
    </div>
  `;
}

function renderPanel(panel, isGrpo) {
  if (!panel) return "";
  const badgeCls = panel.verified ? "ok" : "err";
  const badgeIcon = panel.verified ? "&#10003;" : "&#10007;";

  const codeContent =
    panel.extracted_sql ||
    (panel.extracted_json ? JSON.stringify(panel.extracted_json, null, 2) : panel.answer_body);

  const thinkHtml = panel.think_trace
    ? `<details class="think-box" open>
         <summary>&lt;think&gt; Reasoning Trace</summary>
         <div class="think-body">${escapeHtml(panel.think_trace)}</div>
       </details>`
    : `<div class="error-banner">Missing required <code>&lt;think&gt;...&lt;/think&gt;</code> reasoning block.</div>`;

  const errHtml =
    !panel.verified && panel.error
      ? `<div class="error-banner"><strong>Verifier Diagnostic:</strong> ${escapeHtml(panel.error)}</div>`
      : "";

  return `
    <div class="panel-head">
      <div class="panel-title">${escapeHtml(panel.model_label)}</div>
      <span class="badge ${badgeCls}">${badgeIcon} ${escapeHtml(panel.badge_text)}</span>
    </div>

    <div class="reward-bar">
      <span class="reward-pill">Format: <strong>${panel.rewards.format >= 0 ? "+" : ""}${panel.rewards.format}</strong></span>
      <span class="reward-pill">Sandbox Exec: <strong>+${panel.rewards.execution}</strong></span>
      <span class="reward-pill">Hygiene: <strong>${panel.rewards.hygiene >= 0 ? "+" : ""}${panel.rewards.hygiene}</strong></span>
      <span class="reward-pill">Speed: <strong>${panel.tokens_per_sec} tok/s</strong></span>
    </div>

    ${thinkHtml}
    <pre class="code-block">${escapeHtml(codeContent)}</pre>
    ${errHtml}
    ${renderSvgChart(panel.chart)}
    ${renderDataTable(panel.columns, panel.rows)}
  `;
}

function syncLayoutMode() {
  const compare = document.getElementById("compareToggle").checked;
  const grid = document.getElementById("resultsGrid");
  const basePanel = document.getElementById("basePanel");
  grid.classList.toggle("two-col", compare);
  grid.classList.toggle("one-col", !compare);
  basePanel.classList.toggle("hidden", !compare);

  const isLive = document.getElementById("inferenceMode").value === "live";
  document.getElementById("liveConfigBox").classList.toggle("hidden", !isLive);

  const isNpt = state.taskType === "npt_json";
  document.getElementById("ddrPickerWrap").classList.toggle("hidden", !isNpt);
  document.getElementById("trapToggleRow").classList.toggle("hidden", isNpt);
  document.getElementById("promptLabel").textContent = isNpt
    ? "Raw Offshore Daily Drilling Report (WITSML Tags Stripped)"
    : "Engineering Question (North Sea Volve Field)";
}

function setTaskType(taskType) {
  state.taskType = taskType;
  document.querySelectorAll("#taskTabs .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.task === taskType);
  });
  syncLayoutMode();
}

function selectPreset(preset) {
  state.activePresetId = preset.id;
  setTaskType(preset.task_type);
  document.getElementById("trapToggle").checked = Boolean(preset.is_trap);
  document.getElementById("promptInput").value = preset.input;
  document.querySelectorAll(".preset-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.id === preset.id);
  });
}

async function runAnalysis() {
  const runBtn = document.getElementById("runBtn");
  const errBanner = document.getElementById("errorBanner");
  errBanner.classList.add("hidden");
  runBtn.disabled = true;
  runBtn.textContent = "Verifying in DuckDB...";

  try {
    const payload = {
      task_type: state.taskType,
      user_input: document.getElementById("promptInput").value,
      is_trap: document.getElementById("trapToggle").checked,
      compare_base: document.getElementById("compareToggle").checked,
      inference_mode: document.getElementById("inferenceMode").value,
      preset_id: state.activePresetId,
      base_url: document.getElementById("baseUrlInput").value,
      base_model: document.getElementById("baseModelInput").value,
      grpo_model: document.getElementById("grpoModelInput").value,
    };

    const res = await fetch("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Inference failed");
    }

    const baseEl = document.getElementById("basePanel");
    const grpoEl = document.getElementById("grpoPanel");
    grpoEl.classList.add("grpo-highlight");

    baseEl.innerHTML = data.base ? renderPanel(data.base, false) : "";
    grpoEl.innerHTML = renderPanel(data.grpo, true);
    syncLayoutMode();
  } catch (err) {
    errBanner.textContent = err.message;
    errBanner.classList.remove("hidden");
  } finally {
    runBtn.disabled = false;
    runBtn.textContent = "Run & Verify in DuckDB";
  }
}

async function initApp() {
  const [statusRes, presetsRes, ddrRes] = await Promise.all([
    fetch("/api/status"),
    fetch("/api/presets"),
    fetch("/api/ddr-samples"),
  ]);

  const status = await statusRes.json();
  if (status.db_ready) {
    document.getElementById("dbStats").innerHTML = `
      <span class="stat-chip">DB: <strong>${escapeHtml(status.db_path)}</strong></span>
      <span class="stat-chip">Production: <strong>${status.tables.daily_production.toLocaleString()}</strong> rows</span>
      <span class="stat-chip">DDR Logs: <strong>${status.tables.drilling_activities.toLocaleString()}</strong> rows</span>
      <span class="stat-chip">NPT Events: <strong>${status.tables.npt_events.toLocaleString()}</strong></span>
    `;
    document.getElementById("schemaDdlBox").textContent = status.schema_ddl;
    document.getElementById("baseUrlInput").value = status.defaults.base_url;
    document.getElementById("baseModelInput").value = status.defaults.base_model;
    document.getElementById("grpoModelInput").value = status.defaults.grpo_model;
  }

  const presetsData = await presetsRes.json();
  state.presets = presetsData.presets || [];
  const listEl = document.getElementById("presetList");
  listEl.innerHTML = "";
  state.presets.forEach((p) => {
    const btn = document.createElement("button");
    btn.className = "preset-btn";
    btn.dataset.id = p.id;
    const tag = p.task_type === "npt_json" ? "DDR → NPT JSON" : p.is_trap ? "Trap Refusal" : "DuckDB SQL";
    btn.innerHTML = `${escapeHtml(p.title)}<span class="preset-meta">${tag}</span>`;
    btn.addEventListener("click", () => {
      selectPreset(p);
      runAnalysis();
    });
    listEl.appendChild(btn);
  });

  if (ddrRes.ok) {
    const ddrData = await ddrRes.json();
    state.ddrSamples = ddrData.samples || [];
    const sel = document.getElementById("ddrSampleSelect");
    state.ddrSamples.forEach((s, idx) => {
      const opt = document.createElement("option");
      opt.value = String(idx);
      opt.textContent = s.label;
      sel.appendChild(opt);
    });
    sel.addEventListener("change", (e) => {
      const chosen = state.ddrSamples[Number(e.target.value)];
      if (chosen) {
        state.activePresetId = null;
        setTaskType("npt_json");
        document.getElementById("inferenceMode").value = "live";
        syncLayoutMode();
        document.getElementById("promptInput").value = chosen.ddr_text;
      }
    });
  }

  document.querySelectorAll("#taskTabs .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activePresetId = null;
      setTaskType(btn.dataset.task);
    });
  });

  document.getElementById("compareToggle").addEventListener("change", syncLayoutMode);
  document.getElementById("inferenceMode").addEventListener("change", syncLayoutMode);
  document.getElementById("promptInput").addEventListener("input", () => {
    state.activePresetId = null;
  });
  document.getElementById("runBtn").addEventListener("click", runAnalysis);

  if (state.presets.length > 0) {
    selectPreset(state.presets[0]);
    await runAnalysis();
  }
}

window.addEventListener("DOMContentLoaded", initApp);
