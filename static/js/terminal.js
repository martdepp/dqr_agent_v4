/* terminal.js — Bloomberg-style terminal UI logic */

const API = "";          // same origin
const POLL_MS = 3000;    // job list refresh interval

let selectedJobId = null;
let detailPollTimer = null;

// ── Clock ──────────────────────────────────────────────────────────────────
function updateClock() {
  const now = new Date();
  document.getElementById("clock").textContent =
    now.toUTCString().replace("GMT", "UTC").slice(5, 25);
}
setInterval(updateClock, 1000);
updateClock();

// ── Health check ───────────────────────────────────────────────────────────
async function checkHealth() {
  const dot   = document.getElementById("status-dot");
  const label = document.getElementById("status-label");
  try {
    const r = await fetch(`${API}/health`);
    if (r.ok) {
      dot.className = "status-dot ok";
      label.textContent = "AGENT ONLINE";
    } else {
      throw new Error(r.status);
    }
  } catch {
    dot.className = "status-dot err";
    label.textContent = "OFFLINE";
  }
}
setInterval(checkHealth, 10000);
checkHealth();

// ── Job list ───────────────────────────────────────────────────────────────
async function fetchJobs() {
  try {
    const r = await fetch(`${API}/jobs?limit=20`);
    const jobs = await r.json();
    renderJobList(jobs);
    // If selected job is still running, refresh detail too
    if (selectedJobId) {
      const sel = jobs.find(j => j.job_id === selectedJobId);
      if (sel && (sel.status === "running" || sel.status === "pending")) {
        renderDetail(sel);
      } else if (sel && sel.status === "complete" && !detailPollTimer) {
        renderDetail(sel);
      }
    }
  } catch (e) {
    console.warn("Job list fetch failed:", e);
  }
}
setInterval(fetchJobs, POLL_MS);
fetchJobs();

function renderJobList(jobs) {
  const el = document.getElementById("job-list");
  if (!jobs.length) {
    el.innerHTML = '<div class="muted center">No jobs yet</div>';
    return;
  }
  el.innerHTML = jobs.map(j => jobRowHtml(j)).join("");
  // Re-attach click handlers
  el.querySelectorAll(".job-row").forEach(row => {
    row.addEventListener("click", () => selectJob(row.dataset.jobId));
  });
}

function jobRowHtml(j) {
  const filename = j.file_path.split("/").pop();
  const badge = `<span class="job-badge badge-${j.status}">${j.status}</span>`;
  const meta = j.result
    ? `${j.result.metadata.cycle_full || ""} · ${j.result.auto_fixed_count} fixed · ${j.result.author_action_count} comments`
    : timeSince(j.created_at);
  const sel = j.job_id === selectedJobId ? " selected" : "";
  return `
    <div class="job-row${sel}" data-job-id="${j.job_id}">
      <div class="job-row-top">
        <span class="job-filename" title="${j.file_path}">${truncate(filename, 28)}</span>
        ${badge}
      </div>
      <div class="job-meta">${meta}</div>
    </div>`;
}

// ── Job detail ─────────────────────────────────────────────────────────────
async function selectJob(jobId) {
  selectedJobId = jobId;
  // Highlight selected row
  document.querySelectorAll(".job-row").forEach(r => {
    r.classList.toggle("selected", r.dataset.jobId === jobId);
  });
  document.getElementById("detail-job-id").textContent = `/ ${jobId.slice(0, 8)}...`;

  const r = await fetch(`${API}/jobs/${jobId}`);
  const job = await r.json();
  renderDetail(job);
}

function renderDetail(job) {
  const el = document.getElementById("job-detail");
  if (job.status === "pending" || job.status === "running") {
    el.innerHTML = `
      <div class="detail-section">
        <div class="detail-section-title">Status</div>
        <div style="color:var(--blue);font-size:13px">
          <span class="spinner">⟳</span> ${job.status.toUpperCase()}...
        </div>
        <div class="muted" style="margin-top:6px;font-size:10px">
          ${job.file_path.split("/").pop()}
        </div>
      </div>`;
    return;
  }

  if (job.status === "failed") {
    el.innerHTML = `
      <div class="detail-section">
        <div class="detail-section-title">Status</div>
        <div class="error-block">JOB FAILED<br>${escHtml(job.error || "Unknown error")}</div>
      </div>`;
    return;
  }

  const res  = job.result;
  const meta = res.metadata;
  const intent = res.intent;

  el.innerHTML = `
    ${metaSection(meta, res)}
    ${countsSection(res)}
    ${intentSection(intent)}
    ${issuesSection(res.issues)}
  `;
}

function metaSection(meta, res) {
  const dur = res.duration_seconds ? `${res.duration_seconds.toFixed(1)}s` : "—";
  return `
  <div class="detail-section">
    <div class="detail-section-title">File Metadata</div>
    <div class="detail-kv">
      <span class="detail-key">Filename</span>
      <span class="detail-value">${escHtml(meta.filename)}</span>
      <span class="detail-key">Cycle</span>
      <span class="detail-value">${escHtml(meta.cycle_full || "—")}</span>
      <span class="detail-key">Activity</span>
      <span class="detail-value">${escHtml(meta.activity || "—")}</span>
      <span class="detail-key">Country</span>
      <span class="detail-value">${escHtml(meta.country || "—")}</span>
      <span class="detail-key">Analyst</span>
      <span class="detail-value">${escHtml(meta.analyst_initials || "—")}</span>
      <span class="detail-key">Pipeline stage</span>
      <span class="detail-value">${escHtml(meta.pipeline_stage || "—")}</span>
      <span class="detail-key">Duration</span>
      <span class="detail-value">${dur}</span>
      <span class="detail-key">Backup</span>
      <span class="detail-value muted">${escHtml(res.backup_path || "—")}</span>
    </div>
  </div>`;
}

function countsSection(res) {
  const critCount = res.issues.filter(i => i.severity === 4).length;
  return `
  <div class="counts-row">
    <div class="count-box">
      <div class="count-num">${res.issues.length}</div>
      <div class="count-label">TOTAL ISSUES</div>
    </div>
    <div class="count-box">
      <div class="count-num green">${res.auto_fixed_count}</div>
      <div class="count-label">AUTO-FIXED</div>
    </div>
    <div class="count-box">
      <div class="count-num amber">${res.author_action_count}</div>
      <div class="count-label">AUTHOR ACTION</div>
    </div>
    <div class="count-box">
      <div class="count-num ${critCount > 0 ? "red" : ""}">${critCount}</div>
      <div class="count-label">CRITICAL</div>
    </div>
  </div>`;
}

function intentSection(intent) {
  if (!intent) return "";
  const sections = (intent.survey_sections || []).join(", ") || "—";
  const ops = (intent.key_operations || []).join(", ") || "—";
  return `
  <div class="detail-section">
    <div class="detail-section-title">Inferred Intent</div>
    <div class="detail-kv">
      <span class="detail-key">Stage</span>
      <span class="detail-value">${escHtml(intent.pipeline_stage || "—")}</span>
      <span class="detail-key">Description</span>
      <span class="detail-value">${escHtml(intent.activity_description || "—")}</span>
      <span class="detail-key">Survey sections</span>
      <span class="detail-value">${escHtml(sections)}</span>
      <span class="detail-key">Key operations</span>
      <span class="detail-value">${escHtml(ops)}</span>
    </div>
  </div>`;
}

function issuesSection(issues) {
  if (!issues || !issues.length) {
    return `<div class="detail-section"><div class="muted center">No issues found</div></div>`;
  }

  const rows = issues.map(iss => {
    const sevClass = `sev-${iss.severity}`;
    const sevLabel = ["", "TRIVIAL", "MINOR", "MAJOR", "CRITICAL"][iss.severity] || "?";
    const ln = iss.line_number ? `L${iss.line_number}` : "—";
    const tag = iss.auto_fixed
      ? `<span class="fixed-tag">AUTO-FIXED</span>`
      : iss.severity >= 4
        ? `<span class="critical-tag">CRITICAL</span>`
        : `<span class="comment-tag">DQR COMMENT</span>`;
    const code = iss.original_code
      ? `<div class="muted" style="font-size:10px;margin-top:3px">${escHtml(truncate(iss.original_code.trim(), 80))}</div>`
      : "";
    return `
      <tr>
        <td class="${sevClass}" style="white-space:nowrap">${sevLabel}</td>
        <td class="muted">${escHtml(ln)}</td>
        <td class="muted">${escHtml(iss.category)}</td>
        <td>${escHtml(iss.description)}${code}</td>
        <td>${tag}</td>
      </tr>`;
  }).join("");

  return `
  <div class="detail-section">
    <div class="detail-section-title">Issues Found (${issues.length})</div>
    <table class="issues-table">
      <thead>
        <tr>
          <th>SEV</th><th>LINE</th><th>CATEGORY</th>
          <th>DESCRIPTION</th><th>ACTION</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
  </div>`;
}

// ── Manual trigger ─────────────────────────────────────────────────────────
async function triggerReview() {
  const input = document.getElementById("file-path-input");
  const msg   = document.getElementById("trigger-msg");
  const path  = input.value.trim().replace(/^["']|["']$/g, "");
  if (!path) return;

  msg.textContent = "Submitting...";
  msg.className = "trigger-msg";

  try {
    const r = await fetch(`${API}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_path: path }),
    });
    const data = await r.json();
    if (r.ok) {
      msg.textContent = `✓ Job ${data.job_id.slice(0, 8)} started`;
      input.value = "";
      fetchJobs();
      setTimeout(() => selectJob(data.job_id), 300);
    } else {
      msg.className = "trigger-msg err";
      msg.textContent = `✗ ${data.detail || "Error"}`;
    }
  } catch (e) {
    msg.className = "trigger-msg err";
    msg.textContent = `✗ Network error`;
  }
}

// Allow Enter key in input
document.getElementById("file-path-input").addEventListener("keydown", e => {
  if (e.key === "Enter") triggerReview();
});

// ── Helpers ────────────────────────────────────────────────────────────────
function escHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function truncate(str, n) {
  return str.length > n ? str.slice(0, n) + "…" : str;
}

function timeSince(isoStr) {
  const diff = Math.floor((Date.now() - new Date(isoStr)) / 1000);
  if (diff < 60)  return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff/60)}m ago`;
  return `${Math.floor(diff/3600)}h ago`;
}


// ══════════════════════════════════════════════════════════
//  MULTI-AGENT PANEL
// ══════════════════════════════════════════════════════════

let selectedMultiJobId = null;

// Poll multi-agent jobs
async function fetchMultiJobs() {
  try {
    const r = await fetch(`${API}/multi/jobs?limit=20`);
    if (!r.ok) return;
    const jobs = await r.json();
    renderMultiJobList(jobs);
    if (selectedMultiJobId) {
      const sel = jobs.find(j => j.job_id === selectedMultiJobId);
      if (sel) renderMultiJobDetail(sel);
    }
  } catch (e) { /* silent */ }
}
setInterval(fetchMultiJobs, 3000);
fetchMultiJobs();

function renderMultiJobList(jobs) {
  const el = document.getElementById("multi-job-list");
  if (!jobs.length) {
    el.innerHTML = '<div class="muted center">No jobs yet</div>';
    return;
  }
  el.innerHTML = jobs.map(j => multiJobRowHtml(j)).join("");
  el.querySelectorAll(".job-row").forEach(row => {
    row.addEventListener("click", () => selectMultiJob(row.dataset.jobId));
  });
}

function multiJobRowHtml(j) {
  const act   = j.activity_name || "Unknown";
  const badge = `<span class="job-badge badge-${j.status}">${j.status}</span>`;
  const meta  = j.cycle_full
    ? `${j.cycle_full} · ${j.country || ""} · ${j.total_iterations} iter`
    : timeSince(j.started_at);
  const email = j.email_sent ? ` <span class="email-tag">EMAIL SENT</span>` : "";
  const sel   = j.job_id === selectedMultiJobId ? " selected" : "";
  return `
    <div class="job-row${sel}" data-job-id="${j.job_id}">
      <div class="job-row-top">
        <span class="job-filename" title="${escHtml(j.activity_name || '')}">${truncate(act, 26)}</span>
        ${badge}
      </div>
      <div class="job-meta">${meta}${email}</div>
    </div>`;
}

async function selectMultiJob(jobId) {
  selectedMultiJobId = jobId;
  document.querySelectorAll("#multi-job-list .job-row").forEach(r => {
    r.classList.toggle("selected", r.dataset.jobId === jobId);
  });
  document.getElementById("multi-detail-id").textContent = `/ ${jobId.slice(0,8)}...`;
  const r = await fetch(`${API}/multi/jobs/${jobId}`);
  const job = await r.json();
  renderMultiJobDetail(job);
}

function renderMultiJobDetail(job) {
  const el = document.getElementById("multi-job-detail");

  if (job.status === "running" || job.status === "pending") {
    const iterCount = job.total_iterations || 0;
    el.innerHTML = `
      <div class="detail-section">
        <div class="detail-section-title">Status</div>
        <div style="color:var(--blue)"><span class="spinner">⟳</span> Running... 
          (${iterCount} iteration${iterCount !== 1 ? 's' : ''} complete)</div>
        <div class="muted" style="margin-top:6px;font-size:10px">
          ${escHtml(job.activity_name || 'Identifying activity...')}
        </div>
      </div>
      ${job.iterations && job.iterations.length ? iterationTimeline(job.iterations) : ''}`;
    return;
  }

  if (job.status === "failed") {
    el.innerHTML = `
      <div class="detail-section">
        <div class="error-block">FAILED<br>${escHtml(job.error || "Unknown error")}</div>
      </div>`;
    return;
  }

  const verdictColour = {
    "PASS": "var(--green)",
    "NEEDS_REVISION": "var(--amber)",
    "MAX_ITERATIONS": "var(--red)",
  }[job.final_verdict] || "var(--muted)";

  el.innerHTML = `
    <div class="detail-section">
      <div class="detail-section-title">Summary</div>
      <div class="detail-kv">
        <span class="detail-key">Activity</span>
        <span class="detail-value">${escHtml(job.activity_name || '—')}</span>
        <span class="detail-key">Country / Cycle</span>
        <span class="detail-value">${escHtml(job.country || '—')} / ${escHtml(job.cycle_full || '—')}</span>
        <span class="detail-key">Template</span>
        <span class="detail-value">${escHtml(job.template_name || '—')}</span>
        <span class="detail-key">Iterations</span>
        <span class="detail-value">${job.total_iterations}</span>
        <span class="detail-key">Final verdict</span>
        <span class="detail-value" style="color:${verdictColour};font-weight:bold">
          ${escHtml(job.final_verdict || '—')}
        </span>
        <span class="detail-key">Email report</span>
        <span class="detail-value">${job.email_sent
          ? '<span class="email-tag">SENT</span>'
          : '<span style="color:var(--muted)">not sent</span>'}
        </span>
      </div>
    </div>
    ${iterationTimeline(job.iterations || [])}`;
}

function iterationTimeline(iterations) {
  if (!iterations.length) return "";
  const rows = iterations.map(rec => {
    const cls = {
      "PASS":           "iter-pass",
      "NEEDS_REVISION": "iter-revise",
      "MAX_ITERATIONS": "iter-max",
    }[rec.verdict] || "iter-pending";

    const critColour = rec.critical_issues_count > 0 ? "var(--red)" : "var(--green)";
    const actions = (rec.editor_actions_taken || [])
      .map(a => `<div class="muted" style="font-size:10px;margin-top:2px">↳ ${escHtml(a)}</div>`)
      .join("");

    return `
      <div class="iteration-row">
        <div class="iter-badge ${cls}">${rec.iteration}</div>
        <div class="iter-body">
          <div class="iter-title">
            Iteration ${rec.iteration} — 
            <span style="color:${critColour}">${rec.critical_issues_count} critical</span>
            &nbsp;·&nbsp;${rec.major_issues_count} major
            &nbsp;·&nbsp;<span style="color:var(--green)">${rec.auto_fixed_count} auto-fixed</span>
          </div>
          <div class="iter-meta">Verdict: ${escHtml(rec.verdict)}</div>
          ${actions}
        </div>
      </div>`;
  }).join("");

  return `
    <div class="detail-section">
      <div class="detail-section-title">Iteration Timeline</div>
      ${rows}
    </div>`;
}

// Start multi-agent job
async function startMultiAgent() {
  const input = document.getElementById("raw-folder-input");
  const msg   = document.getElementById("multi-trigger-msg");
  const btn   = document.getElementById("multi-start-btn");
  const path  = input.value.trim().replace(/^["']|["']$/g, "");
  if (!path) return;

  btn.disabled = true;
  msg.textContent = "Starting...";
  msg.className = "trigger-msg";

  try {
    const r = await fetch(`${API}/multi/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw_folder_path: path }),
    });
    const data = await r.json();
    if (r.ok) {
      msg.textContent = `✓ Job ${data.job_id.slice(0,8)} started`;
      input.value = "";
      fetchMultiJobs();
      setTimeout(() => selectMultiJob(data.job_id), 400);
    } else {
      msg.className = "trigger-msg err";
      msg.textContent = `✗ ${data.detail || "Error"}`;
    }
  } catch (e) {
    msg.className = "trigger-msg err";
    msg.textContent = "✗ Network error";
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("raw-folder-input").addEventListener("keydown", e => {
  if (e.key === "Enter") startMultiAgent();
});
