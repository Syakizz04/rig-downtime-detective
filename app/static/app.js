/* FYP Scientific-Instrument Square UI + Dark Offshore Slate Charts & Heatmap */

const state = {
  liveOnline: false,
  presets: [],
  ddrSamples: [],
  selectedSqlPresetId: null,
};

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatCell(val) {
  if (val === null || val === undefined) return "—";
  if (typeof val === "number") {
    if (Number.isInteger(val)) return val.toLocaleString();
    if (Math.abs(val) >= 100) return val.toLocaleString(undefined, { maximumFractionDigits: 1 });
    return val.toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  return escapeHtml(val);
}

function resolveMode(presetId) {
  const sel = document.getElementById("inferenceMode").value;
  if (sel === "live") return "live";
  if (sel === "showcase") return "showcase";
  // Auto: presets render instantly (<10 ms) with live DuckDB execution so opening the page never blocks CPU;
  // any custom user question (presetId === null) routes to the live local GGUF server!
  if (presetId) return "showcase";
  return state.liveOnline ? "live" : "showcase";
}

/* ========================================================================= */
/* FYP-STYLE SCIENTIFIC SVG CHART (Mirrored Box, Outside Ticks, No X-Grid)   */
/* ========================================================================= */
function renderInstrumentChart(chart) {
  if (!chart || !chart.labels || !chart.series || chart.series.length === 0) return "";
  const labels = chart.labels;
  const primary = chart.series[0];
  const vals = primary.values.map((v) => Number(v) || 0);
  const maxVal = Math.max(...vals, 1e-6);

  const W = 540;
  const H = 225;
  const padL = 62;
  const padR = 24;
  const padT = 18;
  const padB = 48;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const fmtY = (n) =>
    n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : n.toFixed(n < 2 ? 3 : 1);

  // Y-axis: single faint horizontal gridlines + outside ticks
  const yTicks = [0, 0.5, 1.0]
    .map((frac) => {
      const y = padT + plotH - frac * plotH;
      const val = frac * maxVal;
      const gridLine =
        frac > 0 && frac < 1
          ? `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${padL + plotW}" y2="${y.toFixed(1)}" stroke="#1a2737" stroke-width="1" />`
          : "";
      return `
        ${gridLine}
        <line x1="${padL - 5}" y1="${y.toFixed(1)}" x2="${padL}" y2="${y.toFixed(1)}" stroke="#8ea4be" stroke-width="1.1" />
        <text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" fill="#8ea4be" font-family="IBM Plex Mono, monospace" font-size="10.5" text-anchor="end">${fmtY(val)}</text>
      `;
    })
    .join("");

  // Plot geometry: sharp 0px square bars or crisp solid line (no marker glow)
  let shapes = "";
  if (chart.chart_type === "line" && vals.length > 1) {
    const pts = vals.map((v, i) => {
      const x = padL + (i / (vals.length - 1)) * plotW;
      const y = padT + plotH - (v / maxVal) * plotH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    shapes += `<polyline fill="none" stroke="#38bdf8" stroke-width="2.8" points="${pts.join(" ")}" />`;
    vals.forEach((v, i) => {
      const x = padL + (i / (vals.length - 1)) * plotW;
      const y = padT + plotH - (v / maxVal) * plotH;
      shapes += `<rect x="${(x - 2.5).toFixed(1)}" y="${(y - 2.5).toFixed(1)}" width="5" height="5" fill="#34d399"><title>${escapeHtml(labels[i])}: ${v}</title></rect>`;
    });
  } else {
    const slotW = plotW / Math.max(1, vals.length);
    const barW = Math.max(12, Math.min(46, slotW * 0.58));
    vals.forEach((v, i) => {
      const h = Math.max(2, (v / maxVal) * plotH);
      const x = padL + i * slotW + (slotW - barW) / 2;
      const y = padT + plotH - h;
      shapes += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" fill="#38bdf8"><title>${escapeHtml(labels[i])}: ${v}</title></rect>`;
    });
  }

  // X-axis outside ticks (no vertical gridlines)
  const step = Math.max(1, Math.ceil(labels.length / 7));
  let xTicks = "";
  labels.forEach((lbl, i) => {
    if (i % step !== 0 && i !== labels.length - 1) return;
    const x =
      chart.chart_type === "line" && labels.length > 1
        ? padL + (i / (labels.length - 1)) * plotW
        : padL + (i + 0.5) * (plotW / Math.max(1, labels.length));
    const shortLbl = lbl.length > 11 ? lbl.slice(0, 10) + "…" : lbl;
    xTicks += `
      <line x1="${x.toFixed(1)}" y1="${padT + plotH}" x2="${x.toFixed(1)}" y2="${padT + plotH + 5}" stroke="#8ea4be" stroke-width="1.1" />
      <text x="${x.toFixed(1)}" y="${H - 16}" fill="#8ea4be" font-family="IBM Plex Mono, monospace" font-size="10" text-anchor="middle">${escapeHtml(shortLbl)}</text>
    `;
  });

  // Hairline mirrored 4-sided box (signature of FYP _axis(mirror=True))
  const mirroredBox = `<rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="none" stroke="#8ea4be" stroke-width="1.1" />`;

  return `
    <div class="plot-frame">
      <div class="plot-title">${escapeHtml(primary.name)} vs. ${escapeHtml(chart.x_label)}</div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="225" role="img">
        ${yTicks}
        ${shapes}
        ${mirroredBox}
        ${xTicks}
      </svg>
    </div>
  `;
}

/* ========================================================================= */
/* FYP-STYLE SQUARE MATRIX HEATMAP (xgap=2, ygap=2, Mono Numbers Inside)     */
/* ========================================================================= */
function renderAblationMatrix() {
  const stages = ["Zero-Shot Base", "Stage 1 SFT", "Stage 2 GRPO"];
  const cols = ["Syntax", "Overall EX", "Hard Join", "NPT F1", "Trap"];
  const z = [
    [53.0, 51.0, 5.7, 3.3, 85.0],
    [91.0, 71.0, 31.4, 45.6, 85.0],
    [98.0, 92.0, 88.6, 43.3, 85.0],
  ];

  const W = 540;
  const H = 230;
  const padL = 116;
  const padT = 22;
  const cellW = 78;
  const cellH = 52;
  const gap = 3;

  function cellFill(pct) {
    // Sequential ramp from deep slate (#132030) to saturated cyan (#0284c7 / #38bdf8)
    const t = Math.max(0, Math.min(1, pct / 100));
    const r = Math.round(18 + t * (14 - 18));
    const g = Math.round(30 + t * (145 - 30));
    const b = Math.round(46 + t * (212 - 46));
    return `rgb(${r},${g},${b})`;
  }

  let rects = "";
  stages.forEach((stLabel, rIdx) => {
    const y = padT + rIdx * (cellH + gap);
    rects += `<text x="${padL - 10}" y="${y + cellH / 2 + 4}" fill="#e8eff8" font-family="IBM Plex Sans, sans-serif" font-size="11.5" text-anchor="end">${escapeHtml(stLabel)}</text>`;
    cols.forEach((_, cIdx) => {
      const x = padL + cIdx * (cellW + gap);
      const val = z[rIdx][cIdx];
      rects += `
        <rect x="${x}" y="${y}" width="${cellW}" height="${cellH}" fill="${cellFill(val)}" stroke="#243447" stroke-width="1" />
        <text x="${x + cellW / 2}" y="${y + cellH / 2 + 4.5}" fill="#ffffff" font-family="IBM Plex Mono, monospace" font-size="12.5" font-weight="500" text-anchor="middle">${val.toFixed(1)}%</text>
      `;
    });
  });

  let colLabels = "";
  cols.forEach((cName, cIdx) => {
    const x = padL + cIdx * (cellW + gap) + cellW / 2;
    const y = padT + stages.length * (cellH + gap) + 18;
    colLabels += `<text x="${x}" y="${y}" fill="#8ea4be" font-family="IBM Plex Mono, monospace" font-size="10.5" text-anchor="middle">${escapeHtml(cName)}</text>`;
  });

  const el = document.getElementById("ablationMatrixBox");
  if (el) {
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="230" role="img">${rects}${colLabels}</svg>`;
  }
}

function renderDataTable(columns, rows) {
  if (!columns || !columns.length || !rows || !rows.length) return "";
  const head = columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const body = rows
    .slice(0, 60)
    .map((r) => `<tr>${r.map((cell) => `<td>${formatCell(cell)}</td>`).join("")}</tr>`)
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

/* ========================================================================= */
/* VIEW 1: ASK VOLVE DATA                                                    */
/* ========================================================================= */
function renderSqlResult(panel, modeUsed) {
  const sec = document.getElementById("sqlResultSection");
  sec.classList.remove("hidden");

  // Update Top 4 Square Metric Tiles
  const stEl = document.getElementById("sqlTileStatus");
  stEl.textContent = panel.verified ? "VERIFIED" : "FAILED";
  stEl.className = `tile-value ${panel.verified ? "emerald" : "alert-txt"}`;
  document.getElementById("sqlTileDelta").textContent = panel.badge_text;
  document.getElementById("sqlTileLatency").textContent = `${panel.sql_latency_ms.toFixed(1)} ms`;
  document.getElementById("sqlTileRows").textContent = String(panel.row_count);
  document.getElementById("sqlTileCols").textContent = `${(panel.columns || []).length} columns`;
  document.getElementById("sqlTileSpeed").textContent = `${panel.tokens_per_sec} tok/s`;
  document.getElementById("sqlTileSource").textContent = modeUsed === "live" ? "live local GGUF" : "recorded preset";

  const isRefusal = panel.answer_body && panel.answer_body.trim().toUpperCase().startsWith("UNANSWERABLE");
  let bodyHtml = "";

  if (isRefusal) {
    bodyHtml = `
      <div class="refusal-box">
        <div class="refusal-title">INVARIANT HELD &middot; UNANSWERABLE TRAP REFUSED</div>
        <div>${escapeHtml(panel.answer_body)}</div>
      </div>
    `;
  } else {
    const chartHtml = renderInstrumentChart(panel.chart);
    const tableHtml = renderDataTable(panel.columns, panel.rows);
    bodyHtml = chartHtml && tableHtml
      ? `<div class="two-col">${chartHtml}${tableHtml}</div>`
      : `${chartHtml}${tableHtml}`;
  }

  const errHtml = !panel.verified && panel.error
    ? `<div class="alert-box">Verifier error: ${escapeHtml(panel.error)}</div>`
    : "";

  sec.innerHTML = `
    <div class="square-panel">
      <div class="panel-heading">Verified execution output</div>
      ${bodyHtml}
      ${errHtml}
      <div class="drawer-stack">
        ${
          panel.extracted_sql
            ? `<details class="sq-drawer" open>
                 <summary>Executed DuckDB SQL</summary>
                 <pre class="code-block">${escapeHtml(panel.extracted_sql)}</pre>
               </details>`
            : ""
        }
        ${
          panel.think_trace
            ? `<details class="sq-drawer">
                 <summary>Reasoning trace (&lt;think&gt;)</summary>
                 <div class="think-body">${escapeHtml(panel.think_trace)}</div>
               </details>`
            : ""
        }
      </div>
    </div>
  `;
}

async function streamLiveRequest(payload, onProgress) {
  const res = await fetch("/api/run-stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const errTxt = await res.text();
    throw new Error(errTxt || "Live GGUF stream failed");
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let streamedText = "";
  let finalData = null;

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      const line = part.trim();
      if (!line.startsWith("data:")) continue;
      const evt = JSON.parse(line.slice(5).trim());
      if (evt.type === "delta") {
        streamedText += evt.text;
        onProgress(streamedText, evt.tokens, evt.elapsed);
      } else if (evt.type === "final") {
        finalData = evt;
      } else if (evt.type === "error") {
        throw new Error(evt.detail || "Local GGUF inference error");
      }
    }
  }
  if (!finalData) throw new Error("Stream ended without final verification payload.");
  return finalData;
}

async function runSqlQuery(presetObj = null) {
  const btn = document.getElementById("runSqlBtn");
  const errEl = document.getElementById("sqlErrorBanner");
  const sec = document.getElementById("sqlResultSection");
  errEl.classList.add("hidden");
  btn.disabled = true;

  const question = document.getElementById("sqlPromptInput").value.trim();
  const presetId = presetObj ? presetObj.id : state.selectedSqlPresetId;
  const isTrap = Boolean(presetObj && presetObj.is_trap) || /15\/9-F-99|ESP_MOTOR/i.test(question);
  const mode = resolveMode(presetId);

  const reqBody = {
    task_type: "sql",
    user_input: question,
    is_trap: isTrap,
    compare_base: false,
    inference_mode: mode,
    preset_id: presetId,
    base_url: document.getElementById("baseUrlInput").value,
    grpo_model: document.getElementById("grpoModelInput").value,
  };

  try {
    if (mode === "live") {
      btn.textContent = "Prefilling schema...";
      sec.classList.remove("hidden");
      sec.innerHTML = `
        <div class="square-panel">
          <div class="panel-heading">Live Q4_K_M GGUF stream (CPU)</div>
          <pre id="sqlLiveStreamBox" class="code-block" style="margin-top:0;">Reading Volve schema into CPU KV-cache...</pre>
        </div>
      `;
      const streamBox = document.getElementById("sqlLiveStreamBox");
      document.getElementById("sqlTileStatus").textContent = "THINKING";
      document.getElementById("sqlTileStatus").className = "tile-value cyan-txt";

      const data = await streamLiveRequest(reqBody, (txt, toks, elapsed) => {
        const tps = elapsed > 0 ? (toks / elapsed).toFixed(1) : "—";
        btn.textContent = `Streaming (${toks} tok · ${elapsed}s)`;
        document.getElementById("sqlTileSpeed").textContent = `${tps} tok/s`;
        if (streamBox) streamBox.textContent = txt;
      });
      renderSqlResult(data.grpo, data.mode);
    } else {
      btn.textContent = "Verifying...";
      const res = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Query failed");
      renderSqlResult(data.grpo, data.mode);
    }
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Run & verify";
  }
}

/* ========================================================================= */
/* VIEW 2: RIG REPORT ANALYZER                                               */
/* ========================================================================= */
function renderNptResult(panel) {
  const sec = document.getElementById("nptResultSection");
  const parsed = panel.extracted_json;

  const schemaEl = document.getElementById("nptTileSchema");
  schemaEl.textContent = panel.verified ? "VALID" : "INVALID";
  schemaEl.className = `tile-value ${panel.verified ? "emerald" : "alert-txt"}`;

  if (!parsed) {
    sec.innerHTML = `
      <div class="panel-heading">Structured NPT extraction</div>
      <div class="alert-box">${escapeHtml(panel.error || "Schema validation failed.")}</div>
      <pre class="code-block">${escapeHtml(panel.raw_completion)}</pre>
    `;
    return;
  }

  document.getElementById("nptTileWell").textContent = parsed.wellbore;
  document.getElementById("nptTileDate").textContent = parsed.event_date;
  const hrsEl = document.getElementById("nptTileHours");
  hrsEl.textContent = `${Number(parsed.total_npt_hours).toFixed(1)} h`;
  hrsEl.className = `tile-value ${parsed.has_npt ? "cyan-txt" : "emerald"}`;
  document.getElementById("nptTileFlag").textContent = parsed.has_npt ? "downtime detected" : "normal operations";

  const cards = (parsed.events || [])
    .map((ev) => {
      const isNorm = ev.category === "normal_ops";
      return `
        <div class="incident-sq ${isNorm ? "normal" : ""}">
          <div class="incident-top">
            <span class="incident-cat">${escapeHtml(ev.category)}</span>
            <span>${Number(ev.npt_hours).toFixed(2)} h</span>
          </div>
          <p class="incident-desc">${escapeHtml(ev.root_cause)}</p>
        </div>
      `;
    })
    .join("");

  sec.innerHTML = `
    <div class="panel-heading">Extracted NPT incidents</div>
    <div class="incident-grid">${cards}</div>
    ${renderInstrumentChart(panel.chart)}
    <div class="drawer-stack">
      <details class="sq-drawer">
        <summary>Validated Pydantic JSON</summary>
        <pre class="code-block">${escapeHtml(JSON.stringify(parsed, null, 2))}</pre>
      </details>
      ${
        panel.think_trace
          ? `<details class="sq-drawer">
               <summary>Reasoning trace (&lt;think&gt;)</summary>
               <div class="think-body">${escapeHtml(panel.think_trace)}</div>
             </details>`
          : ""
      }
    </div>
  `;
}

async function runNptExtraction(presetId = null) {
  const btn = document.getElementById("runNptBtn");
  const errEl = document.getElementById("nptErrorBanner");
  errEl.classList.add("hidden");
  btn.disabled = true;
  btn.textContent = "Extracting...";

  const ddrText = document.getElementById("nptPromptInput").value.trim();
  const mode = resolveMode(presetId);
  const reqBody = {
    task_type: "npt_json",
    user_input: ddrText,
    is_trap: false,
    compare_base: false,
    inference_mode: mode,
    preset_id: presetId,
    base_url: document.getElementById("baseUrlInput").value,
    grpo_model: document.getElementById("grpoModelInput").value,
  };

  try {
    if (mode === "live") {
      const sec = document.getElementById("nptResultSection");
      btn.textContent = "Prefilling DDR...";
      sec.innerHTML = `
        <div class="panel-heading">Live Q4_K_M GGUF stream (CPU)</div>
        <pre id="nptLiveStreamBox" class="code-block" style="margin-top:0;">Analyzing hourly rig report on CPU...</pre>
      `;
      const streamBox = document.getElementById("nptLiveStreamBox");
      const data = await streamLiveRequest(reqBody, (txt, toks, elapsed) => {
        btn.textContent = `Streaming (${toks} tok · ${elapsed}s)`;
        if (streamBox) streamBox.textContent = txt;
      });
      renderNptResult(data.grpo);
    } else {
      const res = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Extraction failed");
      renderNptResult(data.grpo);
    }
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Extract NPT events";
  }
}

/* ========================================================================= */
/* VIEW 3: FAILURE-MODE ABLATION                                             */
/* ========================================================================= */
function renderCompareSquare(panel, label) {
  if (!panel) return "";
  const tagCls = panel.verified ? "ok" : "err";
  const code = panel.extracted_sql || (panel.extracted_json ? JSON.stringify(panel.extracted_json, null, 2) : panel.answer_body);

  return `
    <div class="compare-head">
      <strong>${escapeHtml(label)}</strong>
      <span class="status-tag ${tagCls}">${escapeHtml(panel.badge_text)}</span>
    </div>
    <pre class="code-block" style="margin-top:0;">${escapeHtml(code)}</pre>
    ${!panel.verified && panel.error ? `<div class="alert-box">${escapeHtml(panel.error)}</div>` : ""}
    ${renderDataTable(panel.columns, panel.rows)}
  `;
}

async function loadComparisonScenario(preset) {
  document.querySelectorAll("#compareChips .preset-sq").forEach((b) => {
    b.classList.toggle("active", b.dataset.id === preset.id);
  });
  document.getElementById("comparePromptBox").innerHTML = `<strong>Prompt:</strong> ${escapeHtml(preset.input.slice(0, 320))}${preset.input.length > 320 ? "…" : ""}`;

  const res = await fetch("/api/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      task_type: preset.task_type,
      user_input: preset.input,
      is_trap: preset.is_trap,
      compare_base: true,
      inference_mode: "showcase",
      preset_id: preset.id,
    }),
  });
  const data = await res.json();
  if (res.ok) {
    document.getElementById("compareBaseCard").innerHTML = renderCompareSquare(data.base, "Anchor: Zero-Shot Base");
    document.getElementById("compareGrpoCard").innerHTML = renderCompareSquare(data.grpo, "Proposed: Stage 2 GRPO");
  }
}

/* ========================================================================= */
/* NAVIGATION & BOOTSTRAP                                                    */
/* ========================================================================= */
function switchTab(tabId) {
  document.querySelectorAll(".tab-panel").forEach((el) => {
    el.classList.toggle("hidden", el.id !== tabId);
  });
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabId);
  });
}

async function initApp() {
  renderAblationMatrix();

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("settingsBtn").addEventListener("click", () => {
    document.getElementById("settingsDrawer").classList.toggle("hidden");
  });

  const [statusRes, presetsRes, ddrRes] = await Promise.all([
    fetch("/api/status"),
    fetch("/api/presets"),
    fetch("/api/ddr-samples"),
  ]);

  const status = await statusRes.json();
  state.liveOnline = Boolean(status.live_llm_online);
  const badge = document.getElementById("engineBadge");
  if (state.liveOnline) {
    badge.textContent = "● Live GGUF up";
    badge.classList.add("live");
  } else {
    badge.textContent = "○ Recorded mode";
  }

  if (status.db_ready) {
    document.getElementById("dbRailCaption").innerHTML =
      `${status.tables.daily_production.toLocaleString()} prod rows &middot; 7 wells<br>` +
      `${status.tables.drilling_activities.toLocaleString()} DDR logs &middot; ${status.tables.npt_events.toLocaleString()} NPT`;
    document.getElementById("schemaDdlBox").textContent = status.schema_ddl;
    document.getElementById("baseUrlInput").value = status.defaults.base_url;
    document.getElementById("grpoModelInput").value = status.defaults.grpo_model;
  }

  const presetsData = await presetsRes.json();
  state.presets = presetsData.presets || [];

  const sqlChipsEl = document.getElementById("sqlPresetChips");
  const sqlPresets = state.presets.filter((p) => p.task_type === "sql");
  sqlPresets.forEach((p) => {
    const b = document.createElement("button");
    b.className = "preset-sq";
    b.dataset.id = p.id;
    b.textContent = p.title;
    b.addEventListener("click", () => {
      state.selectedSqlPresetId = p.id;
      document.querySelectorAll("#sqlPresetChips .preset-sq").forEach((x) => x.classList.toggle("active", x.dataset.id === p.id));
      document.getElementById("sqlPromptInput").value = p.input;
      runSqlQuery(p);
    });
    sqlChipsEl.appendChild(b);
  });

  const ddrPreset = state.presets.find((p) => p.task_type === "npt_json");
  if (ddrPreset) {
    document.getElementById("nptPromptInput").value = ddrPreset.input;
  }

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
      if (e.target.value === "preset" && ddrPreset) {
        document.getElementById("nptPromptInput").value = ddrPreset.input;
      } else {
        const chosen = state.ddrSamples[Number(e.target.value)];
        if (chosen) document.getElementById("nptPromptInput").value = chosen.ddr_text;
      }
    });
  }

  const cmpChipsEl = document.getElementById("compareChips");
  state.presets.forEach((p) => {
    const b = document.createElement("button");
    b.className = "preset-sq";
    b.dataset.id = p.id;
    b.textContent = p.title;
    b.addEventListener("click", () => loadComparisonScenario(p));
    cmpChipsEl.appendChild(b);
  });

  document.getElementById("sqlPromptInput").addEventListener("input", () => {
    state.selectedSqlPresetId = null;
    document.querySelectorAll("#sqlPresetChips .preset-sq").forEach((x) => x.classList.remove("active"));
  });
  document.getElementById("runSqlBtn").addEventListener("click", () => runSqlQuery(null));
  document.getElementById("runNptBtn").addEventListener("click", () => {
    const isPreset = document.getElementById("ddrSampleSelect").value === "preset";
    runNptExtraction(isPreset && ddrPreset ? ddrPreset.id : null);
  });

  if (sqlPresets.length > 0) {
    state.selectedSqlPresetId = sqlPresets[0].id;
    document.querySelector("#sqlPresetChips .preset-sq")?.classList.add("active");
    document.getElementById("sqlPromptInput").value = sqlPresets[0].input;
    await runSqlQuery(sqlPresets[0]);
  }
  if (ddrPreset) {
    runNptExtraction(ddrPreset.id);
  }
  if (state.presets.length > 0) {
    loadComparisonScenario(state.presets[0]);
  }
}

window.addEventListener("DOMContentLoaded", initApp);
