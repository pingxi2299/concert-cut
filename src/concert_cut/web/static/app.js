"use strict";

// ============================================================
// 狀態
// ============================================================
const S = {
  projects: [],
  name: null,          // 目前專案名稱
  project: null,       // 伺服器回傳的專案資料
  segs: [],            // [{kind, start, end, title, label, exp}]
  selected: -1,
  dirty: false,
  undo: [],
  scores: null,
  pps: 1,              // 每秒幾像素
  fitPps: 1,
  rendering: false,
  subSongs: [],        // 每首歌的字幕資訊
  subLines: [],        // 所有字幕句子（依時間排序），預覽用
  follow: true,        // 播放時時間軸是否跟著播放頭捲動（使用者自己捲動時會暫停）
};
const KIND_ZH = { song: "歌曲", mc: "MC", other: "其他" };
const MIN_LEN = 0.5;   // 段落最短秒數
const $ = (id) => document.getElementById(id);
const video = $("video");

// ============================================================
// 工具
// ============================================================
async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "content-type": "application/json", "x-concert-cut": "1", ...(opts.headers || {}) },
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join("；");
    throw new Error(msg || `HTTP ${res.status}`);
  }
  return data;
}

function fmt(t, tenths = false) {
  t = Math.max(0, t);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  const ss = tenths ? s.toFixed(1).padStart(4, "0") : String(Math.floor(s)).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${String(m).padStart(2, "0")}:${ss}`;
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) node[k] = v;
  }
  for (const c of children) if (c != null) node.append(c);
  return node;
}

function toast(msg, type = "", action = null) {
  const t = el("div", { class: `toast ${type}` }, msg);
  if (action) t.append(el("button", { class: "btn tool", textContent: action.label, onclick: action.fn }));
  $("toasts").append(t);
  setTimeout(() => t.remove(), type === "error" ? 8000 : 5000);
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function pollJob(id, onUpdate) {
  for (;;) {
    const job = await api(`/api/jobs/${id}`);
    onUpdate(job);
    if (job.status !== "running") return job;
    await sleep(500);
  }
}

// ============================================================
// 首頁與專案列表
// ============================================================
async function loadProjects() {
  S.projects = await api("/api/projects");
  const sel = $("project-select");
  sel.replaceChildren(...S.projects.map((p) => el("option", { value: p.name, textContent: p.name })));
  sel.hidden = S.projects.length === 0 || !S.name;
  if (S.name) sel.value = S.name;

  const list = $("recent-list");
  list.replaceChildren(
    ...S.projects.map((p) =>
      el("li", {},
        el("button", { onclick: () => (location.hash = `#/p/${encodeURIComponent(p.name)}`) },
          el("span", {}, p.name),
          el("span", { class: `meta${p.source_exists ? "" : " warn"}` },
            p.source_exists ? `${p.songs} 首歌 · ${fmt(p.duration)}` : "找不到原始影片"),
        ),
      ),
    ),
  );
  $("recent").hidden = S.projects.length === 0;
}

function showHome() {
  S.name = null;
  $("home").hidden = false;
  $("editor").hidden = true;
  $("new-btn").hidden = true;
  $("project-select").hidden = true;
  video.removeAttribute("src");
  video.load();
  document.title = "Concert Cut";
}

// 首頁：影片路徑和歌手都填了（或勾了不連網）才能開始分析
function homeReady() {
  const path = $("path-input").value.trim();
  const artistOk = $("home-artist").value.trim() || $("p-offline").checked;
  $("analyze-btn").disabled = !(path && artistOk);
  return !$("analyze-btn").disabled;
}

// 選檔案／資料夾：App 裡用原生 Finder 視窗，瀏覽器裡請後端跳出系統視窗
const nativeApi = () => (window.pywebview && window.pywebview.api) || null;

async function choosePath(kind) {
  const n = nativeApi();
  if (n) return kind === "folder" ? await n.pick_folder() : await n.pick_video();
  const r = await api(kind === "folder" ? "/api/pick-folder" : "/api/pick", { method: "POST" });
  return r.path;
}

async function pickFile() {
  try {
    const path = await choosePath("video");
    if (path) {
      $("path-input").value = path;
      if (homeReady()) startAnalyze(path);
      else $("home-artist").focus(); // 還沒填歌手：先填再按開始分析
    }
  } catch (e) {
    toast(e.message, "error");
    $("path-input").focus();
  }
}

async function startAnalyze(path) {
  const stem = path.split("/").pop().replace(/\.[^.]+$/, "");
  if (S.projects.some((p) => p.name === stem) &&
      !confirm(`「${stem}」已經分析過了。重新分析會覆蓋你在網頁上做的修改（舊的會備份成 timeline.json.bak），確定嗎？`)) {
    return;
  }
  const body = {
    path,
    reclassify: $("p-reclassify").checked,
    music_threshold: parseFloat($("p-music").value),
    speech_threshold: parseFloat($("p-speech").value),
    min_song: parseFloat($("p-minsong").value),
    max_song: parseFloat($("p-maxsong").value),
    max_mc_gap: parseFloat($("p-mcgap").value),
    setlist: $("home-setlist").value.trim() || null,
    artist: $("home-artist").value.trim() || null,
    setlist_ordered: $("home-ordered").checked,
    online: !$("p-offline").checked,
  };
  try {
    const job = await api("/api/analyze", { method: "POST", body: JSON.stringify(body) });
    await followAnalyzeJob(job);
  } catch (e) {
    toast(e.message, "error");
  }
}

// 顯示工作進度視窗，等工作結束；失敗時把錯誤留在視窗上
async function followJobOverlay(job, title, failTitle) {
  const overlay = $("job-overlay");
  overlay.hidden = false;
  $("job-close").hidden = true;
  const cancelBtn = $("job-cancel");
  cancelBtn.hidden = false;
  cancelBtn.disabled = !!job.cancel_requested;
  cancelBtn.textContent = job.cancel_requested ? "取消中…" : "取消";
  cancelBtn.onclick = async () => {
    cancelBtn.disabled = true;
    cancelBtn.textContent = "取消中…（等目前這首處理完）";
    try {
      await api(`/api/jobs/${job.id}/cancel`, { method: "POST" });
    } catch (e) {
      toast(e.message, "error");
      cancelBtn.disabled = false;
      cancelBtn.textContent = "取消";
    }
  };
  $("job-title").textContent = title;
  $("job-fill").style.width = "0";
  document.querySelector(".eq").classList.remove("stopped");
  const final = await pollJob(job.id, (j) => {
    const { done, total, label } = j.progress;
    $("job-fill").style.width = total ? `${(100 * done) / total}%` : "4%";
    $("job-meta").textContent = total ? `${done} / ${total} ${label}` : "準備中…";
    $("job-log").textContent = j.log.join("\n");
  });
  document.querySelector(".eq").classList.add("stopped");
  cancelBtn.hidden = true;
  cancelBtn.onclick = null;
  if (final.status === "done" || final.status === "cancelled") {
    overlay.hidden = true;
  } else {
    $("job-title").textContent = failTitle;
    $("job-meta").textContent = final.error;
    $("job-close").hidden = false;
  }
  return final;
}

async function followAnalyzeJob(job) {
  const final = await followJobOverlay(job, `分析中：${job.project || ""}`, "分析失敗");
  if (final.status === "cancelled") {
    toast("已取消分析");
    await loadProjects();
    return;
  }
  if (final.status === "done") {
    await loadProjects();
    const target = final.result.project;
    if (currentRoute === target) {
      await openProject(target); // 重新分析目前開著的專案：網址沒變，要手動重新載入
    } else {
      location.hash = `#/p/${encodeURIComponent(target)}`;
    }
  }
}

// ============================================================
// 歌詞字幕
// ============================================================
async function loadSubtitles() {
  const data = await api(`/api/projects/${encodeURIComponent(S.name)}/subtitles`).catch(() => ({ songs: [] }));
  S.subSongs = data.songs || [];
  S.subLines = S.subSongs.flatMap((s) => s.lines).sort((a, b) => a.start - b.start);
}

function subtitleFor(seg) {
  return S.subSongs.find((s) => {
    const overlap = Math.min(s.end, seg.end) - Math.max(s.start, seg.start);
    return overlap > 0.5 * Math.min(s.end - s.start, seg.end - seg.start);
  });
}

function updateSubPreview(t) {
  const box = $("sub-preview");
  // 二分搜尋：最後一句開始時間 <= t 的
  let lo = 0, hi = S.subLines.length - 1, found = null;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (S.subLines[mid].start <= t) { found = S.subLines[mid]; lo = mid + 1; } else hi = mid - 1;
  }
  if (!found || t > found.end) { box.hidden = true; return; }
  box.querySelector(".sub-o").textContent = found.text;
  box.querySelector(".sub-t").textContent = found.translation || "";
  box.hidden = false;
}

function openSubsDialog() {
  $("subs-dialog").hidden = false;
}

async function startSubtitles() {
  $("subs-dialog").hidden = true;
  if (!(await save())) return;
  try {
    const job = await api(`/api/projects/${encodeURIComponent(S.name)}/subtitles`, {
      method: "POST",
      body: JSON.stringify({
        translator: $("subs-translator").value,
        redo: $("subs-redo").checked,
        whisper_fallback: $("subs-whisper").checked,
      }),
    });
    await followSubtitlesJob(job);
  } catch (e) {
    toast(e.message, "error");
  }
}

async function followSubtitlesJob(job) {
  const final = await followJobOverlay(job, "產生歌詞字幕中…", "產生字幕失敗");
  if (S.name === job.project) {
    await loadSubtitles();
    renderRows();
    updateSubPreview(video.currentTime || 0);
  }
  if (final.status === "cancelled") return toast("已取消。已經做好的字幕有保留");
  if (final.status !== "done") return;
  const r = final.result || {};
  const parts = [`完成 ${r.done.length} 首`];
  if (r.skipped.length) parts.push(`略過 ${r.skipped.length} 首（已經有字幕）`);
  if (r.missing.length) parts.push(`${r.missing.length} 首找不到歌詞`);
  if (!r.translator) parts.push("沒有翻譯");
  toast(parts.join("，"), r.missing.length ? "" : "ok");
}

// ============================================================
// 辨識歌名
// ============================================================
function openIdentifyDialog() {
  $("setlist-input").value = S.project?.setlist || "";
  $("artist-input").value = S.project?.artist || "";
  $("id-ordered").checked = S.project?.setlist_ordered ?? true;
  identifyReady();
  $("identify-dialog").hidden = false;
  ($("artist-input").value.trim() ? $("setlist-input") : $("artist-input")).focus();
}

function identifyReady() {
  const ok = $("artist-input").value.trim() || !$("id-online").checked;
  $("identify-start").disabled = !ok;
  return !!ok;
}

async function startIdentify() {
  if (!identifyReady()) return $("artist-input").focus();
  $("identify-dialog").hidden = true;
  if (!(await save())) return;
  try {
    const job = await api(`/api/projects/${encodeURIComponent(S.name)}/identify`, {
      method: "POST",
      body: JSON.stringify({
        setlist: $("setlist-input").value,
        online: $("id-online").checked,
        overwrite: $("id-overwrite").checked,
        artist: $("artist-input").value.trim(),
        setlist_ordered: $("id-ordered").checked,
      }),
    });
    await followIdentifyJob(job);
  } catch (e) {
    toast(e.message, "error");
  }
}

async function followIdentifyJob(job) {
  const final = await followJobOverlay(job, "辨識歌名中…", "辨識失敗");
  if (final.status === "cancelled") {
    if (S.name === job.project) await openProject(S.name);
    toast("已取消辨識。已經認出的歌名有保留");
    return;
  }
  if (final.status !== "done") return;
  if (S.name === job.project) await openProject(S.name);
  const r = final.result || {};
  const parts = [];
  if (r.shazam) parts.push(`Shazam 認出 ${r.shazam} 首`);
  if (r.lyrics) parts.push(`歌詞比對認出 ${r.lyrics} 首`);
  if (r.setlist) parts.push(`歌單填入 ${r.setlist} 首`);
  if (r.online_failed) parts.push("連不上 Shazam");
  if (r.setlist_mismatch) parts.push("歌單和偵測到的歌有些對不上");
  const missing = (r.missing || []).length;
  if (missing) {
    toast(`${parts.join("，") || "沒有新認出的歌"}。還有 ${missing} 首沒有歌名`, "", {
      label: "貼上歌單", fn: openIdentifyDialog,
    });
  } else {
    toast(`${parts.join("，") || "完成"}，每首歌都有歌名了`, "ok");
  }
}

// ============================================================
// 開啟專案
// ============================================================
async function openProject(name) {
  let data;
  try {
    data = await api(`/api/projects/${encodeURIComponent(name)}`);
  } catch (e) {
    toast(e.message, "error");
    location.hash = "";
    return;
  }
  S.name = name;
  S.project = data;
  S.segs = data.segments.map((s) => ({
    kind: s.kind, start: s.start, end: s.end, title: s.title || "", label: s.label, exp: s.kind === "song",
    artist: s.artist || "", source: s.title_source || null, cover_of: s.cover_of || "",
  }));
  S.selected = -1;
  S.undo = [];
  markSaved();
  S.scores = await api(`/api/projects/${encodeURIComponent(name)}/scores`).catch(() => null);
  await loadSubtitles();

  $("home").hidden = true;
  $("editor").hidden = false;
  $("new-btn").hidden = false;
  document.title = `${name} · Concert Cut`;
  await loadProjects();

  $("video-missing").hidden = data.source_exists;
  video.hidden = !data.source_exists;
  $("render-btn").disabled = !data.source_exists;
  renderExportDest();
  if (data.source_exists) video.src = `/api/projects/${encodeURIComponent(name)}/video`;

  requestAnimationFrame(() => {
    fitZoom();
    renderAll();
  });
}

// ============================================================
// 編輯操作
// ============================================================
function snapshot() {
  return JSON.stringify({ segs: S.segs, selected: S.selected });
}

function mutate(fn) {
  const before = snapshot();
  fn();
  if (snapshot() === before) return;
  S.undo.push(before);
  if (S.undo.length > 200) S.undo.shift();
  relabel();
  refreshDirty();
  renderAll();
}

function undo() {
  const prev = S.undo.pop();
  if (!prev) return;
  const { segs, selected } = JSON.parse(prev);
  S.segs = segs;
  S.selected = selected;
  relabel();
  refreshDirty();
  renderAll();
}

function relabel() {
  const n = {};
  for (const s of S.segs) {
    n[s.kind] = (n[s.kind] || 0) + 1;
    s.label = `${s.kind}_${String(n[s.kind]).padStart(2, "0")}`;
  }
}

// 只比較會存進 timeline.json 的欄位（勾選輸出不算修改）
function timelineKey() {
  return JSON.stringify(S.segs.map((s) => [s.kind, s.start, s.end, s.title || ""]));
}

function markSaved() {
  S.savedKey = timelineKey();
  refreshDirty();
}

function refreshDirty() {
  setDirty(S.savedKey !== undefined && timelineKey() !== S.savedKey);
}

function setDirty(d) {
  S.dirty = d;
  $("save-btn").disabled = !d;
  const st = $("save-state");
  st.textContent = d ? "● 尚未儲存" : "已儲存";
  st.classList.toggle("dirty", d);
}

const touching = (a, b) => a && b && Math.abs(a.end - b.start) < 0.05;

function segAt(t) {
  return S.segs.findIndex((s) => t >= s.start && t < s.end);
}

function splitAtPlayhead() {
  const t = video.currentTime;
  const i = segAt(t);
  if (i < 0) return toast("播放位置不在任何段落裡");
  const s = S.segs[i];
  if (t - s.start < MIN_LEN || s.end - t < MIN_LEN) return toast("太靠近段落邊界，無法切開");
  mutate(() => {
    S.segs.splice(i + 1, 0, { ...s, start: t, title: "" });
    s.end = t;
    S.selected = i + 1;
  });
}

function mergeNext() {
  const i = S.selected;
  if (i < 0 || i >= S.segs.length - 1) return toast("先選一個段落（不能是最後一段）");
  mutate(() => {
    const a = S.segs[i], b = S.segs[i + 1];
    a.end = b.end;
    a.title = a.title || b.title;
    a.exp = a.exp || b.exp;
    S.segs.splice(i + 1, 1);
  });
}

// 移動段落 i 的開始（edge="start"）或結束（edge="end"）；相鄰段落相接時一起移動
function moveEdge(i, edge, t) {
  const segs = S.segs;
  const s = segs[i];
  const dur = S.project.duration;
  if (edge === "start") {
    const prev = segs[i - 1];
    if (touching(prev, s)) {
      t = clamp(t, prev.start + MIN_LEN, s.end - MIN_LEN);
      prev.end = t;
    } else {
      t = clamp(t, prev ? prev.end : 0, s.end - MIN_LEN);
    }
    s.start = t;
  } else {
    const next = segs[i + 1];
    if (touching(s, next)) {
      t = clamp(t, s.start + MIN_LEN, next.end - MIN_LEN);
      next.start = t;
    } else {
      t = clamp(t, s.start + MIN_LEN, next ? next.start : dur);
    }
    s.end = t;
  }
}

function setEdgeToPlayhead(edge) {
  if (S.selected < 0) return toast("先選一個段落");
  mutate(() => moveEdge(S.selected, edge, video.currentTime));
}

function setKind(i, kind) {
  mutate(() => {
    S.segs[i].kind = kind;
    S.segs[i].exp = kind === "song"; // 預設只輸出歌曲；改類型時跟著切換
  });
}

function select(i, { seek = false, scrollRow = false } = {}) {
  S.selected = i;
  if (seek && i >= 0) video.currentTime = S.segs[i].start;
  renderRows();
  renderLane();
  if (scrollRow && i >= 0) {
    const row = $("rows").children[i];
    if (row) row.scrollIntoView({ block: "nearest" });
  }
}

async function save() {
  if (!S.dirty) return true;
  try {
    const data = await api(`/api/projects/${encodeURIComponent(S.name)}/timeline`, {
      method: "PUT",
      body: JSON.stringify({
        segments: S.segs.map((s) => ({
          kind: s.kind, start: s.start, end: s.end, title: s.title || null,
          artist: s.artist || null, title_source: s.title ? s.source : null,
          cover_of: s.cover_of || null,
        })),
      }),
    });
    S.project = data;
    data.segments.forEach((s, i) => (S.segs[i].label = s.label));
    markSaved();
    renderRows();
    return true;
  } catch (e) {
    toast(`儲存失敗：${e.message}`, "error");
    return false;
  }
}

// ============================================================
// 輸出
// ============================================================
async function renderSelected() {
  if (S.rendering) return;
  const indices = S.segs.map((s, i) => (s.exp ? i : -1)).filter((i) => i >= 0);
  if (!indices.length) return toast("沒有勾選任何段落");
  if (!(await save())) return;
  try {
    // 這場第一次輸出：先問要放哪裡（之後記住，可以按「更改…」換）
    if (!S.project.export_dir && !(await chooseExportDir())) return;
    const job = await api(`/api/projects/${encodeURIComponent(S.name)}/render`, {
      method: "POST",
      body: JSON.stringify({ indices, pad: parseFloat($("pad").value) || 0, burn: $("burn-check").checked }),
    });
    await followRenderJob(job);
  } catch (e) {
    toast(e.message, "error");
  }
}

async function followRenderJob(job) {
  S.rendering = true;
  $("render-btn").disabled = true;
  $("render-progress").hidden = false;
  const final = await pollJob(job.id, (j) => {
    const { done, total, label } = j.progress;
    $("render-fill").style.width = total ? `${(100 * done) / total}%` : "3%";
    $("render-label").textContent = total ? `${Math.min(done + 1, total)}/${total} ${label}` : "準備中…";
  });
  S.rendering = false;
  $("render-btn").disabled = !S.project?.source_exists;
  $("render-progress").hidden = true;
  if (final.status === "done") {
    const n = final.result.outputs.length;
    toast(`已輸出 ${n} 段`, "ok", { label: "打開資料夾", fn: () => reveal(null) });
    if (S.name === job.project) {
      const data = await api(`/api/projects/${encodeURIComponent(S.name)}`);
      S.project.outputs = data.outputs;
      renderRows();
    }
  } else {
    toast(`輸出失敗：${final.error}`, "error");
  }
}

// 每場演唱會各自記住輸出資料夾
async function chooseExportDir() {
  try {
    const path = await choosePath("folder");
    if (!path) return false;
    const r = await api(`/api/projects/${encodeURIComponent(S.name)}/export-dir`, {
      method: "PUT",
      body: JSON.stringify({ export_dir: path }),
    });
    S.project.export_dir = r.export_dir;
    const data = await api(`/api/projects/${encodeURIComponent(S.name)}`);
    S.project.outputs = data.outputs;
    renderExportDest();
    renderRows();
    return true;
  } catch (e) {
    toast(e.message, "error");
    return false;
  }
}

function renderExportDest() {
  const dir = S.project?.export_dir;
  const btn = $("reveal-btn");
  btn.textContent = dir ? dir.replace(/\/+$/, "").split("/").pop() : "第一次輸出時選擇";
  btn.title = dir ? `${dir}\n（點一下在 Finder 中打開）` : "";
  btn.disabled = !dir;
  $("export-dir-btn").textContent = dir ? "更改…" : "選擇…";
}

async function reveal(index) {
  try {
    await api(`/api/projects/${encodeURIComponent(S.name)}/reveal`, {
      method: "POST",
      body: JSON.stringify({ index }),
    });
  } catch (e) {
    toast(e.message, "error");
  }
}

// ============================================================
// 畫面：段落列表
// ============================================================
function renderRows() {
  const rows = $("rows");
  const outputs = (!S.dirty && S.project?.outputs) || [];
  rows.replaceChildren(
    ...S.segs.map((s, i) => {
      const kindSel = el("select", {
        title: "段落類型（1／2／3）",
        onchange: (e) => setKind(i, e.target.value),
        onclick: (e) => e.stopPropagation(),
      }, ...["song", "mc", "other"].map((k) => el("option", { value: k, textContent: KIND_ZH[k], selected: s.kind === k })));
      const title = el("input", {
        class: "title",
        type: "text",
        value: s.title,
        placeholder: s.kind === "song" ? "歌名" : "",
        onclick: (e) => e.stopPropagation(),
        onchange: (e) => mutate(() => {
          const seg = S.segs[i];
          seg.title = e.target.value.trim();
          seg.source = seg.title ? "manual" : null;
          seg.artist = "";
          seg.cover_of = "";
        }),
        onkeydown: (e) => { if (e.key === "Enter" || e.key === "Escape") e.target.blur(); },
      });
      const exp = el("input", {
        type: "checkbox",
        class: "exp",
        title: "輸出這一段",
        checked: s.exp,
        onclick: (e) => e.stopPropagation(),
        onchange: (e) => { S.segs[i].exp = e.target.checked; renderCounts(); },
      });
      return el("li", {
        class: `row k-${s.kind}${i === S.selected ? " selected" : ""}`,
        onclick: () => select(i, { seek: true }),
        ondblclick: () => { select(i, { seek: true }); video.play(); },
      },
        el("span", { class: "stripe" }),
        exp,
        el("div", { class: "line1" }, el("span", { class: "label", textContent: s.label }), title),
        kindSel,
        el("div", { class: "line2" },
          el("span", { textContent: `${fmt(s.start, true)} – ${fmt(s.end, true)}` }),
          el("span", { textContent: `${((s.end - s.start) / 60).toFixed(1)} 分` }),
          s.artist ? el("span", { class: "artist", textContent: s.artist, title: s.artist }) : null,
          s.cover_of ? el("span", { class: "cover", textContent: `原唱 ${s.cover_of}`, title: "翻唱" }) : null,
          s.title && s.source ? el("span", {
            class: `badge src-${s.source}`,
            textContent: { shazam: "Shazam", lyrics: "歌詞", setlist: "歌單", manual: "手動" }[s.source],
            title: "歌名來源",
          }) : null,
          (() => {
            if (s.kind !== "song") return null;
            const sub = subtitleFor(s);
            if (!sub) return null;
            const weak = sub.source !== "whisper" && sub.anchored_ratio < 0.15;
            return el("span", {
              class: `badge subs${weak ? " weak" : ""}`,
              textContent: weak ? "字幕（可能不準）" : "字幕",
              title: `${sub.lines.length} 句，直接對上 ${Math.round(sub.anchored_ratio * 100)}%` + (sub.translator ? "，已翻譯" : ""),
            });
          })(),
          outputs[i] ? el("span", { class: "done", textContent: "✓ 已輸出" }) : null,
        ),
      );
    }),
  );
  renderCounts();
}

function renderCounts() {
  const n = { song: 0, mc: 0, other: 0 };
  S.segs.forEach((s) => n[s.kind]++);
  const exp = S.segs.filter((s) => s.exp).length;
  const c = $("counts");
  c.replaceChildren(
    el("b", { textContent: n.song }), " 首歌 · ",
    el("b", { textContent: n.mc }), " 段 MC · ",
    el("b", { textContent: n.other }), " 段其他",
  );
  const unnamed = S.segs.filter((s) => s.kind === "song" && !s.title).length;
  if (unnamed) c.append(" · ", el("span", { class: "warn", textContent: `${unnamed} 首沒歌名` }));
  $("render-btn").textContent = exp ? `輸出 ${exp} 段` : "輸出";
  const songs = S.segs.filter((s) => s.kind === "song");
  const all = $("check-all-songs");
  all.checked = songs.length > 0 && songs.every((s) => s.exp);
  all.indeterminate = !all.checked && songs.some((s) => s.exp);
}

// ============================================================
// 畫面：時間軸
// ============================================================
function fitZoom() {
  const w = $("tl-scroll").clientWidth - 2;
  S.fitPps = w / Math.max(1, S.project.duration);
  applyZoom(parseInt($("zoom").value, 10), false);
}

function applyZoom(v, keepView = true) {
  const sc = $("tl-scroll");
  const centerT = S.follow ? video.currentTime : (sc.scrollLeft + sc.clientWidth / 2) / S.pps;
  const maxPps = Math.max(S.fitPps * 1.01, 40);
  S.pps = S.fitPps * Math.pow(maxPps / S.fitPps, v / 100);
  $("tl-inner").style.width = `${S.project.duration * S.pps}px`;
  renderLane();
  if (keepView) sc.scrollLeft = centerT * S.pps - sc.clientWidth / 2;
  drawCanvas();
}

function renderLane() {
  if (!S.project) return;
  const lane = $("lane");
  const nodes = [];
  S.segs.forEach((s, i) => {
    const w = (s.end - s.start) * S.pps;
    nodes.push(el("div", {
      class: `block k-${s.kind}${i === S.selected ? " selected" : ""}`,
      dataset: { index: i },
      title: `${s.label}${s.title ? " · " + s.title : ""}\n${fmt(s.start, true)} – ${fmt(s.end, true)}`,
      textContent: w > 50 ? (s.title || s.label) : "",
      style: `left:${s.start * S.pps}px;width:${Math.max(1, w - 1)}px`,
    }));
  });
  // 邊界把手：相接的邊界共用一個
  S.segs.forEach((s, i) => {
    const prev = S.segs[i - 1];
    if (!touching(prev, s)) nodes.push(handle(i, "start", s.start));
    nodes.push(handle(i, "end", s.end));
  });
  lane.replaceChildren(...nodes);
  updatePlayhead();
}

function handle(i, edge, t) {
  const h = el("div", { class: "handle", title: "拖曳調整邊界", style: `left:${t * S.pps}px` });
  h.addEventListener("pointerdown", (e) => startDrag(e, h, i, edge));
  return h;
}

function startDrag(e, h, i, edge) {
  e.preventDefault();
  e.stopPropagation();
  h.classList.add("dragging");
  const before = snapshot();
  const rect = $("tl-inner").getBoundingClientRect();
  const move = (ev) => {
    const t = (ev.clientX - rect.left) / S.pps;
    moveEdge(i, edge, clamp(t, 0, S.project.duration));
    renderLane();
    const s = S.segs[i];
    video.currentTime = edge === "start" ? s.start : s.end;
  };
  const up = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    window.removeEventListener("pointercancel", up);
    h.classList.remove("dragging");
    if (snapshot() !== before) S.undo.push(before);
    S.selected = i;
    refreshDirty();
    renderAll();
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
  window.addEventListener("pointercancel", up);
}

function updatePlayhead() {
  const t = video.currentTime || 0;
  $("playhead").style.left = `${t * S.pps}px`;
  $("clock").textContent = fmt(t, true);
  updateSubPreview(t);
}

function setFollow(on) {
  S.follow = on;
  $("follow-btn").hidden = on;
  if (on) followPlayhead(true);
}

function followPlayhead(center = false) {
  if (!S.follow) return;
  const sc = $("tl-scroll");
  if (center) {
    sc.scrollLeft = video.currentTime * S.pps - sc.clientWidth / 3;
    return;
  }
  const x = video.currentTime * S.pps;
  if (x < sc.scrollLeft || x > sc.scrollLeft + sc.clientWidth - 40) {
    sc.scrollLeft = x - 40;
  }
}

function niceStep(minPx) {
  const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];
  return steps.find((s) => s * S.pps >= minPx) || 3600;
}

function drawCanvas() {
  if (!S.project) return;
  const sc = $("tl-scroll");
  const cv = $("tl-canvas");
  const w = sc.clientWidth;
  const h = cv.clientHeight || 74;
  const dpr = window.devicePixelRatio || 1;
  cv.style.left = `${sc.scrollLeft}px`;
  cv.style.width = `${w}px`;
  cv.width = Math.round(w * dpr);
  cv.height = Math.round(h * dpr);
  const ctx = cv.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const t0 = sc.scrollLeft / S.pps;
  const t1 = (sc.scrollLeft + w) / S.pps;
  const graphTop = 4, graphH = 44, rulerY = graphTop + graphH + 6;

  // 分數曲線
  const sco = S.scores;
  if (sco && sco.music.length) {
    const line = (arr, color) => {
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.25;
      const i0 = Math.max(0, Math.floor(t0 / sco.hop) - 1);
      const i1 = Math.min(arr.length - 1, Math.ceil(t1 / sco.hop) + 1);
      const stride = Math.max(1, Math.floor(1 / (S.pps * sco.hop)));
      for (let i = i0; i <= i1; i += stride) {
        const x = ((i + 0.5) * sco.hop - t0) * S.pps;
        const y = graphTop + graphH * (1 - arr[i]);
        i === i0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
      }
      ctx.stroke();
    };
    ctx.fillStyle = "#ffffff08";
    ctx.fillRect(0, graphTop, w, graphH);
    line(sco.speech, "#e8e8eecc");
    line(sco.music, "#ffb547");
  }

  // 刻度
  ctx.fillStyle = "#8d8f9a";
  ctx.strokeStyle = "#2a2d35";
  ctx.font = "10px ui-monospace, Menlo, monospace";
  const step = niceStep(70);
  for (let t = Math.floor(t0 / step) * step; t <= t1; t += step) {
    const x = Math.round((t - t0) * S.pps) + 0.5;
    ctx.beginPath();
    ctx.moveTo(x, rulerY - 4);
    ctx.lineTo(x, rulerY + 2);
    ctx.stroke();
    ctx.fillText(fmt(t), x + 3, rulerY + 10);
  }
}

function renderAll() {
  renderRows();
  renderLane();
  drawCanvas();
}

// ============================================================
// 事件
// ============================================================
function bind() {
  $("brand").addEventListener("click", (e) => { e.preventDefault(); location.hash = ""; });
  $("new-btn").addEventListener("click", () => (location.hash = ""));
  $("project-select").addEventListener("change", (e) => (location.hash = `#/p/${encodeURIComponent(e.target.value)}`));
  $("pick-btn").addEventListener("click", pickFile);
  for (const id of ["path-input", "home-artist", "p-offline"]) $(id).addEventListener("input", homeReady);
  $("p-offline").addEventListener("change", homeReady);
  $("analyze-form").addEventListener("submit", (e) => {
    e.preventDefault();
    if (!homeReady()) return $("home-artist").focus();
    const p = $("path-input").value.trim().replace(/^['"]|['"]$/g, "");
    startAnalyze(p);
  });
  for (const id of ["artist-input", "id-online"]) $(id).addEventListener("input", identifyReady);
  $("id-online").addEventListener("change", identifyReady);
  $("job-close").addEventListener("click", () => ($("job-overlay").hidden = true));
  $("identify-btn").addEventListener("click", openIdentifyDialog);
  $("subs-btn").addEventListener("click", openSubsDialog);
  $("subs-cancel").addEventListener("click", () => ($("subs-dialog").hidden = true));
  $("subs-start").addEventListener("click", startSubtitles);
  $("identify-cancel").addEventListener("click", () => ($("identify-dialog").hidden = true));
  $("identify-start").addEventListener("click", startIdentify);

  $("play-btn").addEventListener("click", togglePlay);
  $("split-btn").addEventListener("click", splitAtPlayhead);
  $("merge-btn").addEventListener("click", mergeNext);
  $("setstart-btn").addEventListener("click", () => setEdgeToPlayhead("start"));
  $("setend-btn").addEventListener("click", () => setEdgeToPlayhead("end"));
  $("undo-btn").addEventListener("click", undo);
  $("save-btn").addEventListener("click", save);
  $("render-btn").addEventListener("click", renderSelected);
  $("reveal-btn").addEventListener("click", () => reveal(null));
  $("export-dir-btn").addEventListener("click", chooseExportDir);
  $("zoom").addEventListener("input", (e) => applyZoom(parseInt(e.target.value, 10)));
  $("check-all-songs").addEventListener("change", (e) => {
    S.segs.forEach((s) => { if (s.kind === "song") s.exp = e.target.checked; });
    renderRows();
  });

  // 時間軸：按一下跳到那裡；按住左右拖曳（或直接拖播放頭）就跟著移動
  $("tl-inner").addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.classList.contains("handle")) return;
    e.preventDefault();
    const sc = $("tl-scroll");
    // 時間軸捲動時 tl-inner 會跟著移動，所以每次都重新量位置
    const timeAt = (x) => {
      const r = sc.getBoundingClientRect();
      x = clamp(x, r.left + 1, r.right - 1); // 拖到外面時，播放頭停在看得到的邊緣
      return clamp((x - $("tl-inner").getBoundingClientRect().left) / S.pps, 0, S.project.duration);
    };
    const seek = (t) => {
      if (video.fastSeek && !video.paused) video.fastSeek(t); else video.currentTime = t;
      $("playhead").style.left = `${t * S.pps}px`;
      $("clock").textContent = fmt(t, true);
    };
    let lastX = e.clientX;
    const t = timeAt(lastX);
    seek(t);
    const i = segAt(t);
    if (i >= 0 && i !== S.selected) select(i, { scrollRow: true });
    sc.classList.add("scrubbing");
    // 拖到左右邊緣附近：時間軸自動往那邊捲，越靠邊（或拖到外面）越快
    const EDGE = 60, MAX_SPEED = 12; // 每 16ms 最多捲幾像素
    const autoScroll = () => {
      const r = sc.getBoundingClientRect();
      let v = 0;
      if (lastX > r.right - EDGE) v = Math.min(1, (lastX - (r.right - EDGE)) / EDGE);
      else if (lastX < r.left + EDGE) v = -Math.min(1, (r.left + EDGE - lastX) / EDGE);
      if (v) {
        const before = sc.scrollLeft;
        sc.scrollLeft += Math.sign(v) * v * v * MAX_SPEED; // 平方：剛碰到邊緣時很慢，越往外越快
        if (sc.scrollLeft !== before) seek(timeAt(lastX));
      }
    };
    const timer = setInterval(autoScroll, 16);
    const move = (ev) => { lastX = ev.clientX; seek(timeAt(lastX)); };
    const up = () => {
      clearInterval(timer);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      $("tl-scroll").classList.remove("scrubbing");
      const j = segAt(video.currentTime);
      if (j >= 0 && j !== S.selected) select(j, { scrollRow: true });
      // 播放頭此時一定在畫面內：恢復跟隨，但不要把畫面跳開
      S.follow = true;
      $("follow-btn").hidden = true;
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  });
  $("tl-scroll").addEventListener("scroll", drawCanvas, { passive: true });
  // 拖捲軸 = 自己在看別的地方：暫停跟隨
  $("tl-scroll").addEventListener("pointerdown", (e) => {
    if (e.target === $("tl-scroll")) setFollow(false);
  });
  $("tl-scroll").addEventListener("wheel", (e) => {
    if (e.ctrlKey || e.metaKey) {
      // 觸控板捏合／⌘＋滾輪：縮放
      e.preventDefault();
      const z = $("zoom");
      z.value = clamp(parseInt(z.value, 10) - Math.sign(e.deltaY) * 4, 0, 100);
      applyZoom(parseInt(z.value, 10));
      return;
    }
    // 一般滾輪／觸控板：左右捲動時間軸，並暫停跟隨
    e.preventDefault();
    const sc = $("tl-scroll");
    sc.scrollLeft += Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    setFollow(false);
  }, { passive: false });
  $("follow-btn").addEventListener("click", () => setFollow(true));
  window.addEventListener("resize", () => { if (S.project && !$("editor").hidden) fitZoom(); });

  video.addEventListener("play", () => { $("play-btn").textContent = "❚❚"; tick(); });
  video.addEventListener("pause", () => ($("play-btn").textContent = "▶"));
  video.addEventListener("seeked", updatePlayhead);
  video.addEventListener("error", () => {
    if (video.getAttribute("src")) toast("瀏覽器無法播放這支影片的格式（HEVC 請用 Safari 或新版 Chrome）", "error");
  });

  document.addEventListener("keydown", onKey);
  window.addEventListener("beforeunload", (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("hashchange", route);
}

function togglePlay() {
  if (!video.getAttribute("src")) return;
  video.paused ? video.play() : video.pause();
}

function tick() {
  updatePlayhead();
  followPlayhead();
  if (!video.paused) requestAnimationFrame(tick);
}

function onKey(e) {
  if ($("editor").hidden) return;
  const mod = e.metaKey || e.ctrlKey;
  if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); save(); return; }
  const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName) && e.target.type !== "checkbox" && e.target.type !== "range";
  if (typing) return;
  if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); undo(); return; }
  if (mod) return;
  const step = e.shiftKey ? 1 : 5;
  switch (e.key) {
    case " ": e.preventDefault(); togglePlay(); break;
    case "ArrowLeft": e.preventDefault(); video.currentTime = Math.max(0, video.currentTime - step); updatePlayhead(); setFollow(true); break;
    case "ArrowRight": e.preventDefault(); video.currentTime = video.currentTime + step; updatePlayhead(); setFollow(true); break;
    case "ArrowUp": e.preventDefault(); if (S.selected > 0) select(S.selected - 1, { seek: true, scrollRow: true }); break;
    case "ArrowDown": e.preventDefault(); if (S.selected < S.segs.length - 1) select(S.selected + 1, { seek: true, scrollRow: true }); break;
    case "s": case "S": splitAtPlayhead(); break;
    case "m": case "M": mergeNext(); break;
    case "[": setEdgeToPlayhead("start"); break;
    case "]": setEdgeToPlayhead("end"); break;
    case "1": if (S.selected >= 0) setKind(S.selected, "song"); break;
    case "2": if (S.selected >= 0) setKind(S.selected, "mc"); break;
    case "3": if (S.selected >= 0) setKind(S.selected, "other"); break;
  }
}

// ============================================================
// 路由與啟動
// ============================================================
let currentRoute; // undefined：尚未載入過任何頁面
async function route() {
  const m = location.hash.match(/^#\/p\/(.+)$/);
  const target = m ? decodeURIComponent(m[1]) : null;
  if (target === currentRoute) return;
  if (S.dirty && !confirm("有尚未儲存的修改，確定要離開嗎？")) {
    history.replaceState(null, "", currentRoute ? `#/p/${encodeURIComponent(currentRoute)}` : "#");
    return;
  }
  currentRoute = target;
  if (target) await openProject(target);
  else { showHome(); S.savedKey = undefined; setDirty(false); await loadProjects(); }
}

async function resumeJob() {
  const job = await api("/api/jobs/current").catch(() => null);
  if (!job || job.status !== "running") return;
  if (job.kind === "analyze") followAnalyzeJob(job);
  else if (job.kind === "render") followRenderJob(job);
  else if (job.kind === "identify") followIdentifyJob(job);
  else if (job.kind === "subtitles") followSubtitlesJob(job);
}

bind();
route().then(resumeJob);
