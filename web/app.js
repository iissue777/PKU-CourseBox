const state = {
  desktopMode: false,
  videoDownloadMode: "mp4_only", // "mp3_only" | "mp4_only" | "both"
  courses: [],
  selectedTerm: "",
  detailCourse: null,
  detailSubtab: "courseware", // "courseware" | "videos"
  detailFilter: "all", // "all" | "ppt_pdf" | "undownloaded"
  detailSearch: "",
  detailResources: { courseware: [], videos: [] },
  detailCheckedKeys: new Set(),
  tasks: new Map(),
  logs: [],
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3000);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `请求失败 (${res.status})`);
  }
  return data;
}

function switchTab(tabName) {
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

async function refreshStatus() {
  const s = await api("/api/status");
  state.desktopMode = Boolean(s.desktop_mode);
  $("stat-files").textContent = s.stats.courseware_count;
  $("stat-videos").textContent = s.stats.video_count;

  const dot = $("auth-dot");
  const authText = $("auth-text");
  if (s.authenticated) {
    dot.className = "dot dot-on";
    authText.textContent = `已登录：${s.username}`;
    $("btn-logout").classList.remove("hidden");
    $("session-banner").classList.add("hidden");
  } else {
    dot.className = "dot dot-off";
    authText.textContent = "未登录北京大学教学网";
    $("btn-logout").classList.add("hidden");
  }

  const ff = $("ffmpeg-indicator");
  if (s.ffmpeg && s.ffmpeg.available) {
    ff.textContent = "FFmpeg 就绪（可封装 MP4 / 提取 MP3）";
    ff.className = "status-chip ok";
  } else {
    ff.textContent = "未检测到 FFmpeg（仅支持课件同步）";
    ff.className = "status-chip";
  }

  if (!state.desktopMode) {
    $("btn-webview-login").classList.add("hidden");
  }

  updateQueueButtons(Boolean(s.queue_paused));
}

function updateQueueButtons(paused) {
  $("btn-pause-all").classList.toggle("hidden", paused);
  $("btn-resume-all").classList.toggle("hidden", !paused);
}

async function loadCourses() {
  const data = await api("/api/courses");
  state.courses = data.courses || [];
  syncTermOptions();
  renderCourses();
}

function getUniqueTerms() {
  const terms = Array.from(
    new Set(state.courses.map((c) => c.term || "默认学期"))
  );
  return terms.sort((a, b) => b.localeCompare(a, "zh-CN"));
}

function syncTermOptions() {
  const bar = $("term-bar");
  const select = $("term-select");
  if (!state.courses.length) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  const terms = getUniqueTerms();
  if (!state.selectedTerm || (state.selectedTerm !== "__ALL__" && !terms.includes(state.selectedTerm))) {
    state.selectedTerm = terms[0] || "__ALL__";
  }
  select.innerHTML =
    terms.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join("") +
    `<option value="__ALL__">全部学期 (${state.courses.length} 门)</option>`;
  select.value = state.selectedTerm;
}

function getVisibleCourses() {
  if (!state.selectedTerm || state.selectedTerm === "__ALL__") {
    return state.courses;
  }
  return state.courses.filter((c) => (c.term || "默认学期") === state.selectedTerm);
}

function cleanDisplayCourseName(raw) {
  const s = String(raw || "").trim();
  const stripped = s
    .replace(/^[0-9A-Za-z_*()-]+:\s*/, "")
    .replace(/[（(]\d{2,4}[-–]\d{2,4}学年第[123一二三]学期[)）]\s*$/, "")
    .trim();
  return stripped || s;
}

function extractCourseCode(raw) {
  const m = String(raw || "").match(/^([0-9A-Za-z_*()-]+):\s*/);
  return m ? m[1] : "";
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("pku_coursebox_theme", theme);
  $("icon-moon").classList.toggle("hidden", theme === "dark");
  $("icon-sun").classList.toggle("hidden", theme !== "dark");
}

function renderCourses() {
  const empty = $("courses-empty");
  const grid = $("courses-grid");
  if (!state.courses.length) {
    empty.classList.remove("hidden");
    grid.classList.add("hidden");
    return;
  }
  empty.classList.add("hidden");
  grid.classList.remove("hidden");
  grid.innerHTML = "";

  const visible = getVisibleCourses();
  const checkedCount = visible.filter((c) => c.selected).length;
  $("term-count").textContent = `当前显示 ${visible.length} 门课，已勾选 ${checkedCount} 门`;

  for (const c of visible) {
    const cleanName = cleanDisplayCourseName(c.name);
    const code = extractCourseCode(c.name);
    const card = document.createElement("div");
    card.className = `course-card ${c.selected ? "selected" : ""}`;
    card.innerHTML = `
      <div class="course-head">
        <div class="course-title">${escapeHtml(cleanName)}</div>
        <input type="checkbox" ${c.selected ? "checked" : ""} />
      </div>
      ${code ? `<div class="course-code" title="${escapeHtml(code)}">${escapeHtml(code)}</div>` : ""}
      <div class="course-meta">学期：${escapeHtml(c.term || "默认学期")}</div>
      <div class="course-actions">
        <span class="course-meta">${c.last_synced_at ? "已同步 " + escapeHtml(c.last_synced_at.slice(5, 16).replace("T", " ")) : "尚未同步"}</span>
        <button class="btn btn-outline btn-sm btn-open-detail">挑选课件 / 视频 →</button>
      </div>
    `;
    const chk = card.querySelector("input");
    chk.addEventListener("change", async () => {
      await api(`/api/courses/${encodeURIComponent(c.course_id)}/select`, {
        method: "POST",
        body: JSON.stringify({ selected: chk.checked }),
      });
      c.selected = chk.checked ? 1 : 0;
      card.classList.toggle("selected", chk.checked);
      const cnt = getVisibleCourses().filter((x) => x.selected).length;
      $("term-count").textContent = `当前显示 ${getVisibleCourses().length} 门课，已勾选 ${cnt} 门`;
    });
    card.querySelector(".btn-open-detail").addEventListener("click", () => {
      openCourseDetail(c);
    });
    grid.appendChild(card);
  }
}

async function openCourseDetail(course, forceScan = false) {
  state.detailCourse = course;
  state.detailSubtab = "courseware";
  state.detailFilter = "all";
  state.detailSearch = "";
  state.detailCheckedKeys.clear();

  $("detail-course-name").textContent = cleanDisplayCourseName(course.name);
  $("detail-course-term").textContent = `学期：${course.term || "默认学期"}`;
  $("detail-search").value = "";
  $("courses-overview").classList.add("hidden");
  $("course-detail-view").classList.remove("hidden");
  updateDetailSubtabUI();

  const cached = await api(`/api/courses/${encodeURIComponent(course.course_id)}/resources`);
  if (!forceScan && cached.scanned) {
    state.detailResources = cached;
    renderDetailResources();
    return;
  }
  await scanCurrentCourse();
}

async function scanCurrentCourse() {
  if (!state.detailCourse) return;
  $("detail-loading").classList.remove("hidden");
  $("detail-list").innerHTML = "";
  try {
    const res = await api(
      `/api/courses/${encodeURIComponent(state.detailCourse.course_id)}/scan`,
      { method: "POST" }
    );
    state.detailResources = res;
    state.detailCheckedKeys.clear();
    renderDetailResources();
  } catch (e) {
    showToast(e.message);
    $("detail-list").innerHTML = `<div class="empty-state"><p class="muted">${escapeHtml(e.message)}</p></div>`;
  } finally {
    $("detail-loading").classList.add("hidden");
  }
}

function updateDetailSubtabUI() {
  document.querySelectorAll(".subtab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.subtab === state.detailSubtab);
  });
  const isCw = state.detailSubtab === "courseware";
  document.querySelectorAll(".cw-only-chip").forEach((b) => {
    b.classList.toggle("hidden", !isCw);
  });
  document.querySelectorAll(".vid-only-chip").forEach((b) => {
    b.classList.toggle("hidden", isCw);
  });
  if (!isCw && ["pdf", "ppt", "word", "other"].includes(state.detailFilter)) {
    state.detailFilter = "all";
  }
  document.querySelectorAll("#detail-filters .chip-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.filter === state.detailFilter);
  });
}

function isVideoSatisfiedForMode(item, mode) {
  const hasMp4 = Boolean(item.has_mp4);
  const hasMp3 = Boolean(item.has_mp3);
  if (mode === "mp3_only") return hasMp3;
  if (mode === "both") return hasMp4 && hasMp3;
  return hasMp4;
}

function formatVideoModeLabel(mode) {
  if (mode === "mp3_only") return "仅 MP3";
  if (mode === "both") return "MP4+MP3";
  return "仅 MP4";
}

function syncVideoModeUI(mode) {
  const valid = ["mp3_only", "mp4_only", "both"].includes(mode) ? mode : "mp4_only";
  state.videoDownloadMode = valid;
  document.querySelectorAll(".mode-segment .mode-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === valid);
  });
  document.querySelectorAll('input[name="cfg-video-mode"]').forEach((radio) => {
    radio.checked = radio.value === valid;
  });
}

async function setVideoDownloadMode(mode, notify = true) {
  syncVideoModeUI(mode);
  if (state.detailCourse && state.detailSubtab === "videos") {
    renderDetailResources();
  }
  try {
    await api("/api/config", {
      method: "PUT",
      body: JSON.stringify({ video_download_mode: state.videoDownloadMode }),
    });
    if (notify) {
      showToast(`视频下载模式已切换为：${formatVideoModeLabel(state.videoDownloadMode)}`);
    }
  } catch (e) {
    showToast(e.message);
  }
}

function resolveCoursewareCategory(item) {
  if (item.file_category && ["pdf", "ppt", "word", "other"].includes(item.file_category)) {
    return item.file_category;
  }
  const fn = (item.filename || item.title || "").toLowerCase();
  if (/\.pdf$/.test(fn)) return "pdf";
  if (/\.(pptx?|ppsx?)$/.test(fn)) return "ppt";
  if (/\.(docx?|rtf)$/.test(fn)) return "word";
  return "other";
}

function getFilteredDetailItems() {
  const raw =
    state.detailSubtab === "courseware"
      ? state.detailResources.courseware || []
      : state.detailResources.videos || [];
  const kw = state.detailSearch.trim().toLowerCase();

  return raw.filter((item) => {
    if (state.detailFilter === "undownloaded") {
      if (state.detailSubtab === "videos") {
        if (isVideoSatisfiedForMode(item, state.videoDownloadMode)) return false;
      } else if (item.downloaded) {
        return false;
      }
    }
    if (
      state.detailSubtab === "courseware" &&
      ["pdf", "ppt", "word", "other"].includes(state.detailFilter)
    ) {
      if (resolveCoursewareCategory(item) !== state.detailFilter) return false;
    }
    if (kw) {
      const hay = `${item.title || ""} ${item.filename || ""} ${(item.section_path || []).join(" ")}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });
}

function updateDetailBatchButton() {
  const n = state.detailCheckedKeys.size;
  const label = state.detailSubtab === "courseware" ? "批量下载已选课件" : "批量下载已选视频";
  $("btn-detail-batch-dl").textContent = `${label} (${n})`;
}

function renderDetailResources() {
  $("detail-cw-count").textContent = (state.detailResources.courseware || []).length;
  $("detail-vid-count").textContent = (state.detailResources.videos || []).length;
  updateDetailBatchButton();

  const items = getFilteredDetailItems();
  const box = $("detail-list");
  if (!items.length) {
    box.innerHTML = `<div class="empty-state"><p class="muted">当前筛选条件下暂无可显示的${
      state.detailSubtab === "courseware" ? "课件" : "教学视频"
    }。</p></div>`;
    return;
  }

  box.innerHTML = "";
  for (const item of items) {
    const checked = state.detailCheckedKeys.has(item.item_key);
    const row = document.createElement("div");
    row.className = `resource-row ${checked ? "checked" : ""}`;
    const secText = (item.section_path || []).join(" / ") || "-";
    const displayName =
      state.detailSubtab === "courseware" ? item.filename || item.title : item.title;
    const cwCat = state.detailSubtab === "courseware" ? resolveCoursewareCategory(item) : "";
    const typeTag =
      state.detailSubtab === "videos"
        ? `<span class="tag video">${
            item.stream_type === "direct"
              ? "直链 MP4"
              : item.stream_type === "hqy_lazy"
              ? "课堂实录"
              : "HLS 流"
          }</span>`
        : `<span class="tag ${cwCat}">${escapeHtml(guessExtBadge(displayName, item.file_ext))}</span>`;
    const subMeta =
      state.detailSubtab === "videos" && (item.recorded_at || item.teacher)
        ? `时间：${escapeHtml(item.recorded_at || "-")}${
            item.teacher ? ` · 主讲：${escapeHtml(item.teacher)}` : ""
          }`
        : `目录：${escapeHtml(secText)}`;
    let statusBadge = `<span class="badge-new">未下载</span>`;
    if (state.detailSubtab === "videos") {
      if (item.has_mp4 && item.has_mp3) {
        statusBadge = `<span class="badge-done">已同步 MP4+MP3</span>`;
      } else if (item.has_mp4) {
        statusBadge = `<span class="badge-done">已同步 MP4</span>`;
      } else if (item.has_mp3) {
        statusBadge = `<span class="badge-done">已同步 MP3</span>`;
      } else if (item.downloaded) {
        statusBadge = `<span class="badge-done">已同步</span>`;
      }
    } else if (item.downloaded) {
      statusBadge = `<span class="badge-done">已同步</span>`;
    }

    row.innerHTML = `
      <div class="resource-left">
        <input type="checkbox" ${checked ? "checked" : ""} />
        <div class="resource-info">
          <div class="resource-name">${typeTag}${escapeHtml(displayName)}</div>
          <div class="resource-sub">${subMeta}</div>
        </div>
      </div>
      <div class="toolbar">
        ${statusBadge}
        <button class="btn btn-outline btn-sm btn-single-dl">单独下载</button>
      </div>
    `;

    const chk = row.querySelector("input");
    chk.addEventListener("change", () => {
      if (chk.checked) state.detailCheckedKeys.add(item.item_key);
      else state.detailCheckedKeys.delete(item.item_key);
      row.classList.toggle("checked", chk.checked);
      updateDetailBatchButton();
    });

    row.querySelector(".btn-single-dl").addEventListener("click", async () => {
      await downloadSpecificItems([item.item_key]);
    });

    box.appendChild(row);
  }
}

function guessExtBadge(filename, fileExt) {
  if (fileExt) return String(fileExt).replace(/^\./, "").toUpperCase();
  const m = String(filename || "").match(/\.([a-zA-Z0-9]{1,8})$/);
  return m ? m[1].toUpperCase() : "FILE";
}

async function downloadSpecificItems(keys) {
  if (!state.detailCourse || !keys.length) {
    return showToast("请先勾选至少一个课件或视频");
  }
  try {
    const res = await api(
      `/api/courses/${encodeURIComponent(state.detailCourse.course_id)}/download-items`,
      {
        method: "POST",
        body: JSON.stringify({
          item_keys: keys,
          video_download_mode: state.videoDownloadMode,
        }),
      }
    );
    showToast(`已加入下载队列：课件 ${res.queued_files} 份，视频 ${res.queued_videos} 节`);
    switchTab("tasks");
  } catch (e) {
    showToast(e.message);
  }
}

async function loadTasks() {
  const data = await api("/api/tasks");
  state.tasks.clear();
  for (const t of data.tasks || []) {
    state.tasks.set(t.task_id, t);
  }
  updateQueueButtons(Boolean(data.paused));
  renderTasks();
}

function renderTasks() {
  const box = $("tasks-list");
  const list = Array.from(state.tasks.values()).reverse();
  const activeCnt = list.filter((t) => ["queued", "running", "paused"].includes(t.status)).length;
  const doneCnt = list.filter((t) => ["completed", "skipped"].includes(t.status)).length;
  const failCnt = list.filter((t) => t.status === "failed").length;
  $("badge-tasks").textContent = activeCnt;
  if ($("queue-summary")) {
    $("queue-summary").textContent = list.length
      ? `进行中 ${activeCnt} · 已完成 ${doneCnt} · 失败 ${failCnt}`
      : "支持断点续传、并发 HLS 拉流与 FFmpeg 本地极速封装 MP4。";
  }

  if (!list.length) {
    box.innerHTML = `<div class="empty-state"><p class="muted">当前下载队列为空。</p></div>`;
    return;
  }

  box.innerHTML = "";
  for (const t of list) {
    const el = document.createElement("div");
    el.className = "task-item";
    const fillClass =
      t.status === "completed" || t.status === "skipped"
        ? "done"
        : t.status === "failed"
        ? "err"
        : "";
    const tagLabel = t.item_type === "video" ? "视频" : "课件";
    const modeTag =
      t.item_type === "video" && t.video_mode
        ? `<span class="tag ${t.video_mode === "mp3_only" ? "mp3" : "video"}">${escapeHtml(
            formatVideoModeLabel(t.video_mode)
          )}</span>`
        : "";
    const canCancel = ["queued", "running", "paused"].includes(t.status);

    el.innerHTML = `
      <div class="task-top">
        <div>
          <span class="tag ${t.item_type === "video" ? "video" : ""}">${tagLabel}</span>
          ${modeTag}
          <span class="task-title">${escapeHtml(t.title)}</span>
          <span class="muted small"> · ${escapeHtml(t.course_name)} / ${escapeHtml(t.section_path)}</span>
        </div>
        <div class="toolbar">
          <span class="small muted">${escapeHtml(t.message)} (${t.progress}%)</span>
          ${canCancel ? `<button class="btn btn-ghost btn-sm" data-cancel="${t.task_id}">取消</button>` : ""}
        </div>
      </div>
      <div class="progress-track">
        <div class="progress-fill ${fillClass}" style="width:${t.progress}%"></div>
      </div>
    `;
    const cancelBtn = el.querySelector("[data-cancel]");
    if (cancelBtn) {
      cancelBtn.addEventListener("click", async () => {
        await api(`/api/tasks/${t.task_id}/cancel`, { method: "POST" });
      });
    }
    box.appendChild(el);
  }
}

async function loadLogs() {
  const data = await api("/api/logs");
  state.logs = data.logs || [];
  renderLogs();
}

function renderLogs() {
  const box = $("logs-box");
  box.innerHTML = state.logs
    .map(
      (l) =>
        `<div class="log-${l.level}">[${escapeHtml(l.time)}] [${escapeHtml(
          l.level.toUpperCase()
        )}] ${escapeHtml(l.message)}</div>`
    )
    .join("");
  box.scrollTop = box.scrollHeight;
}

async function loadConfig() {
  const cfg = await api("/api/config");
  $("cfg-download-root").value = cfg.download_root;
  $("cfg-file-conc").value = cfg.max_file_concurrency;
  $("cfg-vid-conc").value = cfg.max_video_concurrency;
  $("cfg-hls-conc").value = cfg.hls_segment_concurrency;
  $("cfg-interval").value = cfg.request_interval_ms;
  $("cfg-ffmpeg").value = cfg.ffmpeg_path || "";
  $("cfg-skip-existing").checked = Boolean(cfg.skip_existing);
  const mode = cfg.video_download_mode || (cfg.extract_mp3 ? "both" : "mp4_only");
  syncVideoModeUI(mode);
  $("cfg-gen-readme").checked = Boolean(cfg.generate_readme_index);
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "task_update") {
      state.tasks.set(msg.data.task_id, msg.data);
      renderTasks();
    } else if (msg.type === "tasks_reset") {
      state.tasks.clear();
      for (const t of msg.data) state.tasks.set(t.task_id, t);
      renderTasks();
    } else if (msg.type === "log") {
      state.logs.push(msg.data);
      if (state.logs.length > 300) state.logs.shift();
      renderLogs();
    } else if (msg.type === "stats_update") {
      $("stat-files").textContent = msg.data.courseware_count;
      $("stat-videos").textContent = msg.data.video_count;
      loadCourses();
    } else if (msg.type === "queue_state") {
      updateQueueButtons(Boolean(msg.data.paused));
    } else if (msg.type === "session_expired") {
      $("session-banner").classList.remove("hidden");
      showToast("教学网会话已过期，请重新登录");
    }
  };
  ws.onclose = () => setTimeout(connectWebSocket, 2000);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function bindEvents() {
  $("btn-theme-toggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btn-webview-login").addEventListener("click", async () => {
    const res = await api("/api/auth/open-login", { method: "POST" });
    showToast(res.message);
    // 轮询等待内置登录窗口完成 Cookie 写入
    const timer = setInterval(async () => {
      await refreshStatus();
      if ($("auth-dot").classList.contains("dot-on")) {
        clearInterval(timer);
        showToast("IAAA 登录成功，正在拉取课程...");
        try {
          await api("/api/courses/refresh", { method: "POST" });
          await loadCourses();
        } catch (_) {}
      }
    }, 1500);
    setTimeout(() => clearInterval(timer), 180000);
  });

  $("btn-relogin").addEventListener("click", () => {
    if (state.desktopMode) {
      $("btn-webview-login").click();
    } else {
      $("cookie-modal").classList.remove("hidden");
    }
  });

  $("btn-cookie-modal").addEventListener("click", () => {
    $("cookie-modal").classList.remove("hidden");
  });
  $("btn-cookie-cancel").addEventListener("click", () => {
    $("cookie-modal").classList.add("hidden");
  });
  $("btn-cookie-submit").addEventListener("click", async () => {
    const raw = $("cookie-input").value.trim();
    if (!raw) return showToast("请先粘贴 Cookie 字符串");
    try {
      const res = await api("/api/auth/cookie", {
        method: "POST",
        body: JSON.stringify({ cookie_header: raw }),
      });
      if (res.authenticated) {
        $("cookie-modal").classList.add("hidden");
        $("cookie-input").value = "";
        showToast(`登录成功：${res.username}`);
        await refreshStatus();
      } else {
        showToast(res.message || "Cookie 无效，请重试");
      }
    } catch (e) {
      showToast(e.message);
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" });
    await refreshStatus();
    showToast("已退出会话");
  });

  $("btn-refresh-courses").addEventListener("click", async () => {
    try {
      showToast("正在从北大教学网拉取课程列表...");
      const res = await api("/api/courses/refresh", { method: "POST" });
      await loadCourses();
      showToast(`已刷新 ${res.count} 门课程`);
    } catch (e) {
      showToast(e.message);
    }
  });

  $("btn-start-sync").addEventListener("click", async () => {
    const targetIds = getVisibleCourses()
      .filter((c) => c.selected)
      .map((c) => c.course_id);
    if (!targetIds.length) {
      return showToast("请先在当前学期勾选至少一门课程");
    }
    try {
      const res = await api("/api/sync/start", {
        method: "POST",
        body: JSON.stringify({
          course_ids: targetIds,
          sync_courseware: $("chk-sync-cw").checked,
          sync_videos: $("chk-sync-vid").checked,
          video_download_mode: state.videoDownloadMode,
        }),
      });
      showToast(`已入队：课件 ${res.queued_files} 份，视频 ${res.queued_videos} 节`);
      switchTab("tasks");
    } catch (e) {
      showToast(e.message);
    }
  });

  $("term-select").addEventListener("change", () => {
    state.selectedTerm = $("term-select").value;
    renderCourses();
  });

  $("btn-select-term-all").addEventListener("click", async () => {
    const visible = getVisibleCourses();
    await Promise.all(
      visible.map((c) =>
        api(`/api/courses/${encodeURIComponent(c.course_id)}/select`, {
          method: "POST",
          body: JSON.stringify({ selected: true }),
        }).then(() => {
          c.selected = 1;
        })
      )
    );
    renderCourses();
  });

  $("btn-unselect-term-all").addEventListener("click", async () => {
    const visible = getVisibleCourses();
    await Promise.all(
      visible.map((c) =>
        api(`/api/courses/${encodeURIComponent(c.course_id)}/select`, {
          method: "POST",
          body: JSON.stringify({ selected: false }),
        }).then(() => {
          c.selected = 0;
        })
      )
    );
    renderCourses();
  });

  $("btn-back-courses").addEventListener("click", () => {
    $("course-detail-view").classList.add("hidden");
    $("courses-overview").classList.remove("hidden");
    state.detailCourse = null;
  });

  $("btn-rescan-course").addEventListener("click", () => scanCurrentCourse());

  document.querySelectorAll(".subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.detailSubtab = btn.dataset.subtab;
      state.detailCheckedKeys.clear();
      updateDetailSubtabUI();
      renderDetailResources();
    });
  });

  document.querySelectorAll("#detail-filters .chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.detailFilter = btn.dataset.filter;
      updateDetailSubtabUI();
      renderDetailResources();
    });
  });

  $("detail-search").addEventListener("input", () => {
    state.detailSearch = $("detail-search").value;
    renderDetailResources();
  });

  $("btn-detail-select-all").addEventListener("click", () => {
    for (const item of getFilteredDetailItems()) {
      state.detailCheckedKeys.add(item.item_key);
    }
    renderDetailResources();
  });

  $("btn-detail-clear-sel").addEventListener("click", () => {
    state.detailCheckedKeys.clear();
    renderDetailResources();
  });

  $("btn-detail-batch-dl").addEventListener("click", () => {
    downloadSpecificItems(Array.from(state.detailCheckedKeys));
  });

  $("btn-pause-all").addEventListener("click", async () => {
    await api("/api/tasks/pause", { method: "POST" });
    updateQueueButtons(true);
  });
  $("btn-resume-all").addEventListener("click", async () => {
    await api("/api/tasks/resume", { method: "POST" });
    updateQueueButtons(false);
  });
  $("btn-retry-failed").addEventListener("click", async () => {
    const res = await api("/api/tasks/retry-failed", { method: "POST" });
    showToast(`已重新排队 ${res.retried} 个失败任务`);
  });
  $("btn-clear-done").addEventListener("click", async () => {
    await api("/api/tasks/clear-finished", { method: "POST" });
  });

  document.querySelectorAll(".mode-segment .mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      setVideoDownloadMode(btn.dataset.mode, true);
    });
  });

  document.querySelectorAll('input[name="cfg-video-mode"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      if (radio.checked) {
        syncVideoModeUI(radio.value);
      }
    });
  });

  $("btn-save-config").addEventListener("click", async () => {
    const selectedModeRadio = document.querySelector('input[name="cfg-video-mode"]:checked');
    const selectedMode = selectedModeRadio ? selectedModeRadio.value : state.videoDownloadMode;
    try {
      await api("/api/config", {
        method: "PUT",
        body: JSON.stringify({
          download_root: $("cfg-download-root").value.trim(),
          max_file_concurrency: Number($("cfg-file-conc").value),
          max_video_concurrency: Number($("cfg-vid-conc").value),
          hls_segment_concurrency: Number($("cfg-hls-conc").value),
          request_interval_ms: Number($("cfg-interval").value),
          ffmpeg_path: $("cfg-ffmpeg").value.trim(),
          skip_existing: $("cfg-skip-existing").checked,
          video_download_mode: selectedMode,
          generate_readme_index: $("cfg-gen-readme").checked,
        }),
      });
      syncVideoModeUI(selectedMode);
      await refreshStatus();
      showToast("配置已保存");
    } catch (e) {
      showToast(e.message);
    }
  });

  $("btn-open-folder").addEventListener("click", async () => {
    try {
      await api("/api/system/open-folder", { method: "POST" });
    } catch (e) {
      showToast(e.message);
    }
  });
}

(async function init() {
  applyTheme(localStorage.getItem("pku_coursebox_theme") || "light");
  bindEvents();
  connectWebSocket();
  await Promise.all([refreshStatus(), loadCourses(), loadTasks(), loadLogs(), loadConfig()]);
})();
