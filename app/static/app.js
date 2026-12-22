/* Conversational Chat + Complementary Blue/Amber Charts + 1-Click Follow-Ups */

const state = {
  liveOnline: false,
  presets: [],
  ddrSamples: [],
  brandName: localStorage.getItem("volve_brand_name") || "RIGSIGHT",
  brandLogo: localStorage.getItem("volve_brand_logo") || "/static/logos/logo-1.svg",
  busy: false,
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
  if (presetId) return "showcase";
  return state.liveOnline ? "live" : "showcase";
}

function applyBrandIdentity(name, logoUrl) {
  state.brandName = name;
  state.brandLogo = logoUrl;
  localStorage.setItem("volve_brand_name", name);
  localStorage.setItem("volve_brand_logo", logoUrl);

  document.getElementById("brandNameText").textContent = name;
  document.getElementById("brandLogoImg").src = logoUrl;
  document.getElementById("welcomeLogoImg").src = logoUrl;
  document.getElementById("dynamicFavicon").href = logoUrl;
  document.querySelectorAll(".ai-avatar-img").forEach((img) => {
    img.src = logoUrl;
  });
  document.querySelectorAll(".ai-brand-lbl").forEach((el) => {
    el.textContent = name;
  });

  document.querySelectorAll(".logo-card").forEach((c) => {
    c.classList.toggle("active", c.dataset.logo === logoUrl);
  });
  document.querySelectorAll(".name-card").forEach((c) => {
    c.classList.toggle("active", c.dataset.name === name);
  });
}

/* ========================================================================= */
/* SCIENTIFIC MIRRORED-BOX CHART (Cyan Series + Complementary Amber Peak!)   */
/* ========================================================================= */
function renderInstrumentChart(chart) {
  if (!chart || !chart.labels || !chart.series || chart.series.length === 0) return "";
  const labels = chart.labels;
  const primary = chart.series[0];
  const vals = primary.values.map((v) => Number(v) || 0);
  const maxVal = Math.max(...vals, 1e-6);
  const peakIdx = vals.indexOf(Math.max(...vals));

  const W = 520;
  const H = 210;
  const padL = 60;
  const padR = 20;
  const padT = 16;
  const padB = 44;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const fmtY = (n) =>
    n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : n.toFixed(n < 2 ? 3 : 1);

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
        <text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" fill="#8ea4be" font-family="IBM Plex Mono, monospace" font-size="10" text-anchor="end">${fmtY(val)}</text>
      `;
    })
    .join("");

  let shapes = "";
  if (chart.chart_type === "line" && vals.length > 1) {
    const pts = vals.map((v, i) => {
      const x = padL + (i / (vals.length - 1)) * plotW;
      const y = padT + plotH - (v / maxVal) * plotH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    shapes += `<polyline fill="none" stroke="#38bdf8" stroke-width="2.6" points="${pts.join(" ")}" />`;
    vals.forEach((v, i) => {
      const x = padL + (i / (vals.length - 1)) * plotW;
      const y = padT + plotH - (v / maxVal) * plotH;
      const isPeak = i === peakIdx;
      const sz = isPeak ? 7 : 5;
      const fill = isPeak ? "#f59e0b" : "#38bdf8";
      shapes += `<rect x="${(x - sz / 2).toFixed(1)}" y="${(y - sz / 2).toFixed(1)}" width="${sz}" height="${sz}" fill="${fill}"><title>${escapeHtml(labels[i])}: ${v}</title></rect>`;
    });
  } else {
    const slotW = plotW / Math.max(1, vals.length);
    const barW = Math.max(12, Math.min(44, slotW * 0.58));
    vals.forEach((v, i) => {
      const h = Math.max(2, (v / maxVal) * plotH);
      const x = padL + i * slotW + (slotW - barW) / 2;
      const y = padT + plotH - h;
      // Highlight #1 peak bar in Complementary Amber (#F59E0B), others in Cyan (#38BDF8)
      const fill = i === peakIdx && vals.length > 1 ? "#f59e0b" : "#38bdf8";
      shapes += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" fill="${fill}"><title>${escapeHtml(labels[i])}: ${v}</title></rect>`;
    });
  }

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
      <text x="${x.toFixed(1)}" y="${H - 14}" fill="#8ea4be" font-family="IBM Plex Mono, monospace" font-size="10" text-anchor="middle">${escapeHtml(shortLbl)}</text>
    `;
  });

  const mirroredBox = `<rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="none" stroke="#8ea4be" stroke-width="1.1" />`;

  return `
    <div class="plot-frame">
      <div class="plot-title">${escapeHtml(primary.name)} vs. ${escapeHtml(chart.x_label)} <span style="color:#f59e0b;">(■ peak)</span></div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" height="210" role="img">
        ${yTicks}
        ${shapes}
        ${mirroredBox}
        ${xTicks}
      </svg>
    </div>
  `;
}

function renderDataTable(columns, rows) {
  if (!columns || !columns.length || !rows || !rows.length) return "";
  const head = columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const body = rows
    .slice(0, 50)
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

function renderAblationMatrix() {
  const stages = ["Zero-Shot Base", "Stage 1 SFT", "Stage 2 GRPO"];
  const cols = ["Syntax", "Overall EX", "Hard Join", "NPT F1", "Trap"];
  const z = [
    [53.0, 51.0, 5.7, 3.3, 85.0],
    [91.0, 71.0, 31.4, 45.6, 85.0],
    [98.0, 92.0, 88.6, 43.3, 85.0],
  ];

  const W = 540;
  const H = 220;
  const padL = 114;
  const padT = 18;
  const cellW = 78;
  const cellH = 50;
  const gap = 3;

  function cellFill(pct) {
    const t = Math.max(0, Math.min(1, pct / 100));
    const r = Math.round(18 + t * (12 - 18));
    const g = Math.round(30 + t * (142 - 30));
    const b = Math.round(46 + t * (210 - 46));
    return `rgb(${r},${g},${b})`;
  }

  let rects = "";
  stages.forEach((stLabel, rIdx) => {
    const y = padT + rIdx * (cellH + gap);
    rects += `<text x="${padL - 10}" y="${y + cellH / 2 + 4}" fill="#eaf1f9" font-family="IBM Plex Sans, sans-serif" font-size="11.5" text-anchor="end">${escapeHtml(stLabel)}</text>`;
    cols.forEach((_, cIdx) => {
      const x = padL + cIdx * (cellW + gap);
      const val = z[rIdx][cIdx];
      const stroke = rIdx === 2 && cIdx === 2 ? "#f59e0b" : "#233346";
      const sw = rIdx === 2 && cIdx === 2 ? "2" : "1";
      rects += `
        <rect x="${x}" y="${y}" width="${cellW}" height="${cellH}" fill="${cellFill(val)}" stroke="${stroke}" stroke-width="${sw}" />
        <text x="${x + cellW / 2}" y="${y + cellH / 2 + 4.5}" fill="#ffffff" font-family="IBM Plex Mono, monospace" font-size="12.5" font-weight="500" text-anchor="middle">${val.toFixed(1)}%</text>
      `;
    });
  });

  let colLabels = "";
  cols.forEach((cName, cIdx) => {
    const x = padL + cIdx * (cellW + gap) + cellW / 2;
    const y = padT + stages.length * (cellH + gap) + 16;
    colLabels += `<text x="${x}" y="${y}" fill="#8ea4be" font-family="IBM Plex Mono, monospace" font-size="10.5" text-anchor="middle">${escapeHtml(cName)}</text>`;
  });

  const el = document.getElementById("ablationMatrixBox");
  if (el) el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="220">${rects}${colLabels}</svg>`;
}

/* ========================================================================= */
/* SSE STREAMING HELPER                                                      */
/* ========================================================================= */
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

/* ========================================================================= */
/* VIEW 1: CHATGPT / GEMINI CONVERSATIONAL TURN + 1-CLICK FOLLOW-UPS         */
/* ========================================================================= */
function scrollChatBottom() {
  const sc = document.getElementById("chatScroll");
  sc.scrollTop = sc.scrollHeight;
}

function buildAiTurnHtml(panel, modeUsed) {
  const tagCls = panel.verified ? "ok" : "err";
  const tagIcon = panel.verified ? "&#10003;" : "&#10007;";
  const speedStr = modeUsed === "live" ? ` &middot; ${panel.tokens_per_sec} tok/s` : "";

  const isRefusal = panel.answer_body && panel.answer_body.trim().toUpperCase().startsWith("UNANSWERABLE");
  const chartHtml = !isRefusal ? renderInstrumentChart(panel.chart) : "";
  const tableHtml = !isRefusal ? renderDataTable(panel.columns, panel.rows) : "";
  const dataGrid =
    chartHtml && tableHtml
      ? `<div class="two-col">${chartHtml}${tableHtml}</div>`
      : `${chartHtml}${tableHtml}`;

  const refusalDetail = isRefusal
    ? `<div class="code-block" style="margin-top:0;color:#34d399;">${escapeHtml(panel.answer_body)}</div>`
    : "";

  const errHtml = !panel.verified && panel.error
    ? `<div class="alert-box">${escapeHtml(panel.error)}</div>`
    : "";

  const thinkDrawer = panel.think_trace
    ? `<details class="sq-drawer">
         <summary>Thought process (${panel.think_seconds || 2.5}s)</summary>
         <div class="think-body">${escapeHtml(panel.think_trace)}</div>
       </details>`
    : "";

  const sqlDrawer = panel.extracted_sql
    ? `<details class="sq-drawer">
         <summary>View executed DuckDB SQL</summary>
         <pre class="code-block">${escapeHtml(panel.extracted_sql)}</pre>
       </details>`
    : "";

  const followups = panel.followups || [];
  const followupHtml = followups.length
    ? `<div class="followup-block">
         <div class="followup-label">&#8627; Suggested follow-up questions</div>
         <div class="followup-list">
           ${followups
             .map(
               (q) =>
                 `<button class="followup-btn" data-q="${escapeHtml(q)}">
                    <span>${escapeHtml(q)}</span>
                    <span class="followup-arrow">&rarr;</span>
                  </button>`
             )
             .join("")}
         </div>
       </div>`
    : "";

  return `
    <div class="ai-meta-bar">
      <div class="ai-role">
        <img src="${escapeHtml(state.brandLogo)}" alt="AI" class="ai-avatar-img" />
        <span class="ai-brand-lbl">${escapeHtml(state.brandName)}</span>
      </div>
      <span class="status-tag ${tagCls}">${tagIcon} ${escapeHtml(panel.badge_text)}${speedStr}</span>
    </div>
    <div class="plain-takeaway">${escapeHtml(panel.plain_summary || "")}</div>
    ${refusalDetail}
    ${dataGrid}
    ${errHtml}
    <div class="drawer-row">
      ${thinkDrawer}
      ${sqlDrawer}
    </div>
    ${followupHtml}
  `;
}

async function sendChatPrompt(questionText, presetObj = null) {
  const question = (questionText || "").trim();
  if (!question || state.busy) return;

  state.busy = true;
  const inputEl = document.getElementById("sqlPromptInput");
  const sendBtn = document.getElementById("runSqlBtn");
  inputEl.value = "";
  sendBtn.disabled = true;
  sendBtn.textContent = "Thinking...";

  // Hide welcome screen once first message is sent
  document.getElementById("chatWelcome").classList.add("hidden");
  const thread = document.getElementById("chatThread");

  // 1. Append User Bubble
  const userDiv = document.createElement("div");
  userDiv.className = "msg-user";
  userDiv.textContent = question;
  thread.appendChild(userDiv);

  // 2. Append Assistant Turn Container
  const aiDiv = document.createElement("div");
  aiDiv.className = "msg-ai";
  thread.appendChild(aiDiv);
  scrollChatBottom();

  // Auto-match preset if question matches a known preset verbatim
  let matchedPreset = presetObj;
  if (!matchedPreset) {
    matchedPreset = state.presets.find((p) => p.task_type === "sql" && p.input.trim() === question) || null;
  }

  const presetId = matchedPreset ? matchedPreset.id : null;
  const isTrap = Boolean(matchedPreset && matchedPreset.is_trap) || /15\/9-F-99|ESP_MOTOR/i.test(question);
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
      aiDiv.innerHTML = `
        <div class="ai-meta-bar">
          <div class="ai-role">
            <img src="${escapeHtml(state.brandLogo)}" alt="AI" class="ai-avatar-img" />
            <span class="ai-brand-lbl">${escapeHtml(state.brandName)}</span>
          </div>
          <span id="liveStreamTag" class="status-tag" style="color:#f59e0b;border-color:#f59e0b;">Thinking on CPU...</span>
        </div>
        <pre id="activeStreamPre" class="code-block" style="margin-top:0;">Reading Volve schema into CPU KV-cache...</pre>
      `;
      const preEl = aiDiv.querySelector("#activeStreamPre");
      const tagEl = aiDiv.querySelector("#liveStreamTag");

      const data = await streamLiveRequest(reqBody, (txt, toks, elapsed) => {
        const tps = elapsed > 0 ? (toks / elapsed).toFixed(1) : "—";
        if (tagEl) tagEl.textContent = `Streaming · ${toks} tok (${tps} tok/s)`;
        if (preEl) preEl.textContent = txt;
        scrollChatBottom();
      });
      aiDiv.innerHTML = buildAiTurnHtml(data.grpo, data.mode);
    } else {
      const res = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Query failed");
      aiDiv.innerHTML = buildAiTurnHtml(data.grpo, data.mode);
    }

    // Wire 1-click follow-up buttons inside this assistant turn!
    aiDiv.querySelectorAll(".followup-btn").forEach((fBtn) => {
      fBtn.addEventListener("click", () => {
        sendChatPrompt(fBtn.dataset.q, null);
      });
    });
    scrollChatBottom();
  } catch (err) {
    aiDiv.innerHTML = `<div class="alert-box">Error: ${escapeHtml(err.message)}</div>`;
  } finally {
    state.busy = false;
    sendBtn.disabled = false;
    sendBtn.textContent = "Send →";
  }
}

/* ========================================================================= */
/* VIEW 2: RIG REPORT PARSER                                                 */
/* ========================================================================= */
function renderNptResult(panel) {
  const sec = document.getElementById("nptResultSection");
  const parsed = panel.extracted_json;

  const schemaEl = document.getElementById("nptTileSchema");
  schemaEl.textContent = panel.verified ? "VALID" : "INVALID";
  schemaEl.className = `tile-value ${panel.verified ? "emerald" : "alert-txt"}`;

  if (!parsed) {
    sec.innerHTML = `
      <div class="panel-heading">Extraction output</div>
      <div class="alert-box">${escapeHtml(panel.error || "Schema validation failed.")}</div>
      <pre class="code-block">${escapeHtml(panel.raw_completion)}</pre>
    `;
    return;
  }

  document.getElementById("nptTileWell").textContent = parsed.wellbore;
  document.getElementById("nptTileDate").textContent = parsed.event_date;
  const hrsEl = document.getElementById("nptTileHours");
  hrsEl.textContent = `${Number(parsed.total_npt_hours).toFixed(1)} h`;
  hrsEl.className = `tile-value ${parsed.has_npt ? "amber-txt" : "emerald"}`;

  const cards = (parsed.events || [])
    .map((ev) => {
      const isNorm = ev.category === "normal_ops";
      return `
        <div class="incident-sq ${isNorm ? "normal" : ""}">
          <div class="incident-top">
            <span class="incident-cat">${escapeHtml(ev.category.replace(/_/g, " "))}</span>
            <span>${Number(ev.npt_hours).toFixed(2)} h</span>
          </div>
          <p class="incident-desc">${escapeHtml(ev.root_cause)}</p>
        </div>
      `;
    })
    .join("");

  const followups = panel.followups || [];
  const followupHtml = followups.length
    ? `<div class="followup-block" style="margin-top:0.85rem;">
         <div class="followup-label">&#8627; Explore this wellbore in Chat</div>
         <div class="followup-list">
           ${followups
             .map(
               (q) =>
                 `<button class="followup-btn npt-jump-chat" data-q="${escapeHtml(q)}">
                    <span>${escapeHtml(q)}</span>
                    <span class="followup-arrow">&rarr;</span>
                  </button>`
             )
             .join("")}
         </div>
       </div>`
    : "";

  sec.innerHTML = `
    <div class="panel-heading">Extracted downtime incidents</div>
    <div class="plain-takeaway" style="margin-bottom:0.85rem;">${escapeHtml(panel.plain_summary || "")}</div>
    <div class="incident-grid">${cards}</div>
    ${renderInstrumentChart(panel.chart)}
    <div class="drawer-row" style="margin-top:0.75rem;">
      <details class="sq-drawer">
        <summary>Validated Pydantic JSON</summary>
        <pre class="code-block">${escapeHtml(JSON.stringify(parsed, null, 2))}</pre>
      </details>
      ${
        panel.think_trace
          ? `<details class="sq-drawer">
               <summary>Thought process</summary>
               <div class="think-body">${escapeHtml(panel.think_trace)}</div>
             </details>`
          : ""
      }
    </div>
    ${followupHtml}
  `;

  sec.querySelectorAll(".npt-jump-chat").forEach((b) => {
    b.addEventListener("click", () => {
      switchTab("chat-view");
      sendChatPrompt(b.dataset.q, null);
    });
  });
}

async function runNptExtraction(presetId = null) {
  const btn = document.getElementById("runNptBtn");
  const errEl = document.getElementById("nptErrorBanner");
  errEl.classList.add("hidden");
  btn.disabled = true;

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
      btn.textContent = "Streaming...";
      sec.innerHTML = `
        <div class="panel-heading">Live Q4_K_M GGUF stream</div>
        <pre id="nptLiveStreamBox" class="code-block" style="margin-top:0;">Parsing hourly rig comments...</pre>
      `;
      const streamBox = document.getElementById("nptLiveStreamBox");
      const data = await streamLiveRequest(reqBody, (txt, toks, elapsed) => {
        btn.textContent = `Streaming (${toks} tok · ${elapsed}s)`;
        if (streamBox) streamBox.textContent = txt;
      });
      renderNptResult(data.grpo);
    } else {
      btn.textContent = "Extracting...";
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
    btn.textContent = "Extract downtime";
  }
}

/* ========================================================================= */
/* VIEW 3: BEFORE VS. AFTER FAILURE INSPECTOR                                */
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
  document.getElementById("comparePromptBox").innerHTML = `<strong>Test prompt:</strong> ${escapeHtml(preset.input.slice(0, 280))}${preset.input.length > 280 ? "…" : ""}`;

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
    document.getElementById("compareBaseCard").innerHTML = renderCompareSquare(data.base, "Zero-Shot Base");
    document.getElementById("compareGrpoCard").innerHTML = renderCompareSquare(data.grpo, "Stage 2 GRPO");
  }
}

/* ========================================================================= */
/* ROUTING & INITIALIZATION                                                  */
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
  applyBrandIdentity(state.brandName, state.brandLogo);
  renderAblationMatrix();

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("newChatBtn").addEventListener("click", () => {
    switchTab("chat-view");
    document.getElementById("chatThread").innerHTML = "";
    document.getElementById("chatWelcome").classList.remove("hidden");
    document.getElementById("sqlPromptInput").focus();
  });

  document.getElementById("settingsBtn").addEventListener("click", () => {
    document.getElementById("settingsDrawer").classList.toggle("hidden");
  });

  // Wire Logo & Name Picker Cards
  document.querySelectorAll(".logo-card").forEach((card) => {
    card.addEventListener("click", () => applyBrandIdentity(state.brandName, card.dataset.logo));
  });
  document.querySelectorAll(".name-card").forEach((card) => {
    card.addEventListener("click", () => applyBrandIdentity(card.dataset.name, state.brandLogo));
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
    badge.textContent = "● Live GGUF online";
    badge.classList.add("live");
  } else {
    badge.textContent = "○ Preset preview";
  }

  if (status.db_ready) {
    document.getElementById("dbRailCaption").innerHTML =
      `${status.tables.daily_production.toLocaleString()} prod &middot; ${status.tables.drilling_activities.toLocaleString()} DDR &middot; ${status.tables.npt_events.toLocaleString()} NPT`;
    document.getElementById("schemaDdlBox").textContent = status.schema_ddl;
    document.getElementById("baseUrlInput").value = status.defaults.base_url;
    document.getElementById("grpoModelInput").value = status.defaults.grpo_model;
  }

  const presetsData = await presetsRes.json();
  state.presets = presetsData.presets || [];

  // Populate 4 Starter Cards on Chat Welcome Screen
  const starterEl = document.getElementById("starterGrid");
  const starterLabels = [
    { kicker: "Multi-Table Join", friendly: "Which oil wells had the highest water cut in 2015 after drilling delays?" },
    { kicker: "Field Overview", friendly: "Compare lifetime oil produced vs. total rig breakdown hours across all wells" },
    { kicker: "Monthly Trend", friendly: "Show 2014 monthly water cut and gas-oil ratio for wellbore 15/9-F-12" },
    { kicker: "Safety Guard Test", friendly: "Ask about a fake well (15/9-F-99) to test hallucination refusal" },
  ];
  const sqlPresets = state.presets.filter((p) => p.task_type === "sql");
  sqlPresets.forEach((p, idx) => {
    const meta = starterLabels[idx] || { kicker: "Volve Query", friendly: p.title };
    const btn = document.createElement("button");
    btn.className = "starter-card";
    btn.innerHTML = `
      <div class="starter-kicker">${escapeHtml(meta.kicker)}</div>
      <div class="starter-title">${escapeHtml(meta.friendly)}</div>
    `;
    btn.addEventListener("click", () => sendChatPrompt(p.input, p));
    starterEl.appendChild(btn);
  });

  // Populate View 2 DDR Parser
  const ddrPreset = state.presets.find((p) => p.task_type === "npt_json");
  if (ddrPreset) {
    document.getElementById("nptPromptInput").value = ddrPreset.input;
    runNptExtraction(ddrPreset.id);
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

  // Populate View 3 Before-vs-After chips
  const cmpChipsEl = document.getElementById("compareChips");
  state.presets.forEach((p) => {
    const b = document.createElement("button");
    b.className = "preset-sq";
    b.dataset.id = p.id;
    b.textContent = p.title;
    b.addEventListener("click", () => loadComparisonScenario(p));
    cmpChipsEl.appendChild(b);
  });
  if (state.presets.length > 0) loadComparisonScenario(state.presets[0]);

  // Chat composer Enter-to-send + button click
  const promptInput = document.getElementById("sqlPromptInput");
  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatPrompt(promptInput.value, null);
    }
  });
  document.getElementById("runSqlBtn").addEventListener("click", () => {
    sendChatPrompt(promptInput.value, null);
  });
  document.getElementById("runNptBtn").addEventListener("click", () => {
    const isPreset = document.getElementById("ddrSampleSelect").value === "preset";
    runNptExtraction(isPreset && ddrPreset ? ddrPreset.id : null);
  });
}

window.addEventListener("DOMContentLoaded", initApp);
