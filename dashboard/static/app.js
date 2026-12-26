const REFRESH_INTERVAL_MS = 60_000;
const VALID_STATUSES = new Set(["ok", "warning", "critical", "error"]);

let onboardingData = { users: [] };
let offboardingData = { users: [] };
let onboardingSort = { key: "startDate", asc: true };
let offboardingSort = { key: "endDate", asc: true };
let inFlight = false;

function formatTimestamp(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `Last updated: ${d.toLocaleString()}`;
}

function progressWidth(used, purchased) {
  if (purchased == null || used == null || purchased <= 0) return 0;
  return Math.min(100, Math.round((used / purchased) * 100));
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function renderLicenseCards(data) {
  const container = document.getElementById("license-cards");
  const ts = document.getElementById("licenses-timestamp");

  if (data?.error && !data?.services?.length) {
    container.innerHTML = `<p class="empty">${escapeHtml(data.error)}</p>`;
    ts.textContent = "";
    return;
  }

  if (!data?.services?.length) {
    container.innerHTML = '<p class="empty">No license data available.</p>';
    ts.textContent = "";
    return;
  }

  container.innerHTML = data.services
    .map((svc) => {
      const statusClass = VALID_STATUSES.has(svc.status) ? svc.status : "error";
      const pct = progressWidth(svc.used, svc.purchased);
      const available = escapeHtml(svc.available ?? "—");
      const purchased = escapeHtml(svc.purchased ?? "—");
      const used = escapeHtml(svc.used ?? "—");
      const util =
        svc.utilizationPct != null ? `${escapeHtml(svc.utilizationPct)}% utilized` : "";

      let body = "";
      if (statusClass === "error") {
        body = `<p class="card-error">${escapeHtml(svc.detail || "API error")}</p>`;
      } else {
        body = `
          <div class="license-stats">
            <div class="stat"><div class="value">${used}</div><div class="label">Used</div></div>
            <div class="stat"><div class="value">${purchased}</div><div class="label">Purchased</div></div>
            <div class="stat"><div class="value">${available}</div><div class="label">Available</div></div>
          </div>
          ${
            svc.purchased != null
              ? `<div class="progress-bar"><div class="progress-fill" style="width:${pct}%"></div></div>`
              : ""
          }
          ${util ? `<p class="card-detail">${util}</p>` : ""}
          ${svc.detail ? `<p class="card-detail">${escapeHtml(svc.detail)}</p>` : ""}
        `;
      }

      return `
        <article class="license-card status-${statusClass}">
          <h3>${escapeHtml(svc.label || "Service")}</h3>
          ${body}
        </article>
      `;
    })
    .join("");

  ts.textContent = formatTimestamp(data.generatedAt);
}

function sortRows(rows, key, asc) {
  return [...rows].sort((a, b) => {
    const av = a[key];
    const bv = b[key];
    const aMissing = av == null || av === "";
    const bMissing = bv == null || bv === "";
    if (aMissing && bMissing) return 0;
    if (aMissing) return 1;
    if (bMissing) return -1;
    if (typeof av === "number" && typeof bv === "number") {
      return asc ? av - bv : bv - av;
    }
    const cmp = String(av).localeCompare(String(bv));
    return asc ? cmp : -cmp;
  });
}

function updateSortHeaders(tableId, sortState) {
  document.querySelectorAll(`#${tableId} th[data-sort]`).forEach((th) => {
    if (th.dataset.sort === sortState.key) {
      th.setAttribute("aria-sort", sortState.asc ? "ascending" : "descending");
    } else {
      th.setAttribute("aria-sort", "none");
    }
  });
}

function formatDaysLabel(days, pastSuffix) {
  if (days == null) return "—";
  if (days === 0) return "Today";
  if (days < 0) return `${Math.abs(days)}d ${pastSuffix}`;
  return `${days}d`;
}

function renderPipelineTable(cfg) {
  const { tableId, errorId, data, sortState, colSpan, emptyText, rowHtml } = cfg;
  const tbody = document.querySelector(`#${tableId} tbody`);
  const errorEl = document.getElementById(errorId);

  updateSortHeaders(tableId, sortState);

  if (data.error) {
    errorEl.textContent = data.error;
    errorEl.classList.remove("hidden");
  } else {
    errorEl.textContent = "";
    errorEl.classList.add("hidden");
  }

  const rows = sortRows(data.users || [], sortState.key, sortState.asc);

  if (!rows.length) {
    const msg = data.error ? "Unable to load pipeline." : emptyText;
    tbody.innerHTML = `<tr><td colspan="${colSpan}" class="empty">${escapeHtml(msg)}</td></tr>`;
    return;
  }

  tbody.innerHTML = rows.map(rowHtml).join("");
}

function renderOnboardingTable() {
  renderPipelineTable({
    tableId: "onboarding-table",
    errorId: "onboarding-error",
    data: onboardingData,
    sortState: onboardingSort,
    colSpan: 7,
    emptyText: "No users in onboarding pipeline.",
    rowHtml: (u) => {
      const badge =
        u.badge === "missed_activation"
          ? ' <span class="badge badge-missed">Missed activation</span>'
          : "";
      return `<tr>
        <td>${escapeHtml(u.name || "—")}${badge}</td>
        <td>${escapeHtml(u.email || "—")}</td>
        <td>${escapeHtml(u.department || "—")}</td>
        <td>${escapeHtml(u.roleTitle || "—")}</td>
        <td>${escapeHtml(u.status || "—")}</td>
        <td>${escapeHtml(u.startDate || "—")}</td>
        <td>${escapeHtml(formatDaysLabel(u.daysUntilStart, "ago"))}</td>
      </tr>`;
    },
  });
}

function renderOffboardingTable() {
  renderPipelineTable({
    tableId: "offboarding-table",
    errorId: "offboarding-error",
    data: offboardingData,
    sortState: offboardingSort,
    colSpan: 6,
    emptyText: "No users scheduled for offboarding.",
    rowHtml: (u) => {
      const badge =
        u.badge === "due_today_or_overdue"
          ? ' <span class="badge badge-due">Due today / overdue</span>'
          : "";
      return `<tr>
        <td>${escapeHtml(u.name || "—")}${badge}</td>
        <td>${escapeHtml(u.email || "—")}</td>
        <td>${escapeHtml(u.department || "—")}</td>
        <td>${escapeHtml(u.status || "—")}</td>
        <td>${escapeHtml(u.endDate || "—")}</td>
        <td>${escapeHtml(formatDaysLabel(u.daysUntilEnd, "overdue"))}</td>
      </tr>`;
    },
  });
}

function setupTableSort(tableId, sortState, renderFn) {
  const toggleSort = (th) => {
    const key = th.dataset.sort;
    if (sortState.key === key) {
      sortState.asc = !sortState.asc;
    } else {
      sortState.key = key;
      sortState.asc = true;
    }
    renderFn();
  };

  document.querySelectorAll(`#${tableId} th[data-sort]`).forEach((th) => {
    th.setAttribute("tabindex", "0");
    th.setAttribute("aria-sort", th.dataset.sort === sortState.key ? (sortState.asc ? "ascending" : "descending") : "none");
    th.addEventListener("click", () => toggleSort(th));
    th.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleSort(th);
      }
    });
  });
}

async function fetchJson(path) {
  const resp = await fetch(path, { cache: "no-store" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status} for ${path}`);
  return resp.json();
}

async function refreshAll() {
  if (inFlight) return;
  inFlight = true;

  const btn = document.getElementById("refresh-btn");
  const status = document.getElementById("refresh-status");
  btn.disabled = true;
  status.textContent = "Refreshing…";

  try {
    const [licRes, onRes, offRes] = await Promise.allSettled([
      fetchJson("/api/licenses"),
      fetchJson("/api/pipeline/onboarding"),
      fetchJson("/api/pipeline/offboarding"),
    ]);

    const failures = [];

    if (licRes.status === "fulfilled") {
      renderLicenseCards(licRes.value);
    } else {
      failures.push("licenses");
      renderLicenseCards({ services: [], error: `Failed to load licenses: ${licRes.reason.message}` });
    }

    if (onRes.status === "fulfilled") {
      onboardingData = onRes.value;
    } else {
      failures.push("onboarding");
      onboardingData = { users: [], error: `Failed to load onboarding pipeline: ${onRes.reason.message}` };
    }

    if (offRes.status === "fulfilled") {
      offboardingData = offRes.value;
    } else {
      failures.push("offboarding");
      offboardingData = { users: [], error: `Failed to load offboarding pipeline: ${offRes.reason.message}` };
    }

    renderOnboardingTable();
    renderOffboardingTable();

    if (failures.length) {
      status.textContent = `Updated with errors (${failures.join(", ")}) at ${new Date().toLocaleTimeString()} · auto-refresh every 60s`;
    } else {
      status.textContent = `Updated ${new Date().toLocaleTimeString()} · auto-refresh every 60s`;
    }
  } finally {
    inFlight = false;
    btn.disabled = false;
  }
}

document.getElementById("refresh-btn").addEventListener("click", refreshAll);
setupTableSort("onboarding-table", onboardingSort, renderOnboardingTable);
setupTableSort("offboarding-table", offboardingSort, renderOffboardingTable);

refreshAll();
setInterval(refreshAll, REFRESH_INTERVAL_MS);
