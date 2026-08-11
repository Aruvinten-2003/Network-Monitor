(() => {
  "use strict";

  const NetworkMonitor = window.NetworkMonitor = window.NetworkMonitor || {};
  const state = { devices: [], alerts: [], settings: {}, dashboardRange: "1h" };

  const byId = (id) => document.getElementById(id);
  const valueOr = (value, fallback = "--") => value === null || value === undefined || value === "" ? fallback : value;
  const asArray = (payload, key) => Array.isArray(payload) ? payload : Array.isArray(payload?.[key]) ? payload[key] : [];
  const safe = (value) => String(valueOr(value, ""))
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");

  const setText = (id, value, fallback = "--") => {
    const element = byId(id);
    if (element) element.textContent = valueOr(value, fallback);
  };

  const getCookie = (name) => document.cookie
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith(`${name}=`))
    ?.split("=")
    .slice(1)
    .join("=");

  const request = async (path, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
    if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
      const token = getCookie("_xsrf");
      if (token) headers.set("X-XSRFToken", decodeURIComponent(token));
    }

    const response = await fetch(path, { ...options, method, headers, credentials: "same-origin" });
    const contentType = response.headers.get("content-type") || "";
    const payload = contentType.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) {
      const message = payload?.message || payload?.error || (typeof payload === "string" && payload) || `Request failed (${response.status})`;
      throw new Error(message);
    }
    return payload;
  };

  const formatDateTime = (value, fallback = "--") => {
    if (!value) return fallback;
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return fallback;
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
  };

  const formatRelativeTime = (value) => {
    if (!value) return "Never";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "Unknown";
    const seconds = Math.round((date.getTime() - Date.now()) / 1000);
    const intervals = [["year", 31536000], ["month", 2592000], ["day", 86400], ["hour", 3600], ["minute", 60]];
    const formatter = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
    for (const [unit, size] of intervals) {
      if (Math.abs(seconds) >= size) return formatter.format(Math.round(seconds / size), unit);
    }
    return formatter.format(seconds, "second");
  };

  const formatLatency = (value) => value === null || value === undefined ? "--" : `${Math.round(Number(value))} ms`;
  const formatPercent = (value) => value === null || value === undefined ? "--" : `${Number(value).toFixed(Number(value) % 1 ? 1 : 0)}%`;
  const normalizeStatus = (status) => ["online", "offline", "warning", "unknown", "open", "acknowledged", "resolved"].includes(String(status).toLowerCase()) ? String(status).toLowerCase() : "unknown";
  const normalizeSeverity = (severity) => ["critical", "high", "warning", "info"].includes(String(severity).toLowerCase()) ? String(severity).toLowerCase() : "info";
  const statusBadge = (status) => {
    const normalized = normalizeStatus(status);
    return `<span class="status-badge status-badge--${normalized}"><i></i>${safe(normalized)}</span>`;
  };
  const severityBadge = (severity) => {
    const normalized = normalizeSeverity(severity);
    return `<span class="severity-badge severity-badge--${normalized}">${safe(normalized)}</span>`;
  };

  const deviceId = (device) => valueOr(device.id, device._id);
  const deviceAddress = (device) => valueOr(device.address, valueOr(device.ip_address, device.hostname));
  const deviceMethods = (device) => {
    const methods = device.monitoring_methods || device.methods || [];
    return Array.isArray(methods) ? methods : String(methods).split(",").map((item) => item.trim()).filter(Boolean);
  };
  const deviceIcon = (type) => ({ router: "router", switch: "diagram-3", server: "server", workstation: "pc-display", printer: "printer", firewall: "shield-lock", "access-point": "wifi" })[String(type).toLowerCase()] || "hdd-network";

  const showToast = (message, tone = "info", title = "Network Monitor") => {
    const container = byId("toastContainer");
    if (!container || !window.bootstrap?.Toast) return;
    const toast = document.createElement("div");
    const toneClass = tone === "success" ? "success" : tone === "danger" ? "danger" : tone === "warning" ? "warning" : "";
    toast.className = "toast";
    toast.setAttribute("role", "status");
    toast.setAttribute("aria-live", "polite");
    toast.setAttribute("aria-atomic", "true");
    toast.innerHTML = `<div class="toast-header"><span class="toast-status ${toneClass ? `toast-status--${toneClass}` : ""}"></span><strong class="me-auto">${safe(title)}</strong><button type="button" class="btn-close" data-bs-dismiss="toast" aria-label="Close"></button></div><div class="toast-body">${safe(message)}</div>`;
    container.append(toast);
    const instance = new bootstrap.Toast(toast, { delay: tone === "danger" ? 6500 : 4000 });
    toast.addEventListener("hidden.bs.toast", () => toast.remove(), { once: true });
    instance.show();
  };

  const setConnectionState = (status, detail) => {
    const dot = byId("connectionDot");
    const label = byId("connectionLabel");
    const description = byId("connectionDetail");
    if (dot) dot.className = `connection-dot ${status === "online" ? "is-online" : status === "offline" ? "is-offline" : ""}`;
    if (label) label.textContent = status === "online" ? "Live updates on" : status === "offline" ? "Live updates off" : "Connecting";
    if (description) description.textContent = detail || (status === "online" ? "WebSocket connected" : status === "offline" ? "Retrying automatically" : "Live channel");
  };

  const emptyRow = (columns, message, icon = "inbox") => `<tr><td colspan="${columns}"><div class="empty-table"><span><i class="bi bi-${icon} d-block fs-4 mb-2"></i>${safe(message)}</span></div></td></tr>`;
  const setBusy = (button, busy, busyText = "Saving") => {
    if (!button) return;
    if (!button.dataset.label) button.dataset.label = button.innerHTML;
    button.disabled = busy;
    button.innerHTML = busy ? `<span class="spinner-border spinner-border-sm" aria-hidden="true"></span><span>${safe(busyText)}</span>` : button.dataset.label;
  };

  const initializeCore = () => {
    const page = document.body.dataset.page;
    document.querySelector(`[data-nav="${CSS.escape(page)}"]`)?.classList.add("active");

    const sidebar = byId("appSidebar");
    const toggle = byId("sidebarToggle");
    const backdrop = byId("sidebarBackdrop");
    const closeSidebar = () => {
      sidebar?.classList.remove("is-open");
      if (backdrop) backdrop.hidden = true;
      toggle?.setAttribute("aria-expanded", "false");
    };
    toggle?.addEventListener("click", () => {
      const open = !sidebar?.classList.contains("is-open");
      sidebar?.classList.toggle("is-open", open);
      if (backdrop) backdrop.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
    });
    backdrop?.addEventListener("click", closeSidebar);
    window.addEventListener("resize", () => { if (window.innerWidth >= 992) closeSidebar(); });

    const updateClock = () => {
      const clock = byId("liveClock");
      if (clock) clock.textContent = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date());
    };
    updateClock();
    window.setInterval(updateClock, 1000);

    document.querySelectorAll("[data-password-toggle]").forEach((button) => {
      button.addEventListener("click", () => {
        const input = byId(button.dataset.passwordToggle);
        if (!input) return;
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        button.setAttribute("aria-label", show ? "Hide password" : "Show password");
        button.innerHTML = `<i class="bi bi-eye${show ? "-slash" : ""}"></i>`;
      });
    });

    document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach((element) => new bootstrap.Tooltip(element));
  };

  const updateSidebarCounts = (devices, alerts) => {
    if (devices) setText("sidebarDeviceCount", devices.length, "0");
    if (alerts) setText("sidebarAlertCount", alerts.filter((alert) => normalizeStatus(alert.status) === "open").length, "0");
  };

  const renderDashboardDevices = (devices) => {
    const body = byId("deviceStatusRows");
    if (!body) return;
    if (!devices.length) {
      body.innerHTML = emptyRow(6, "No monitored devices yet", "hdd-network");
      return;
    }
    body.innerHTML = devices.slice(0, 7).map((device) => {
      const id = deviceId(device);
      return `<tr><td><div class="device-cell"><span class="device-cell__icon"><i class="bi bi-${deviceIcon(device.type)}"></i></span><span><strong>${safe(device.name || "Unnamed device")}</strong><small>${safe(deviceAddress(device))}</small></span></div></td><td>${statusBadge(device.status)}</td><td>${safe(device.type || "Other")}</td><td>${safe(formatLatency(device.latency_ms ?? device.latency))}</td><td>${safe(formatRelativeTime(device.last_checked))}</td><td><a class="row-action" href="/devices/${encodeURIComponent(id)}" aria-label="Open ${safe(device.name || "device")}"><i class="bi bi-chevron-right"></i></a></td></tr>`;
    }).join("");
  };

  const renderEvents = (events) => {
    const container = byId("recentEvents");
    if (!container) return;
    if (!events.length) {
      container.innerHTML = '<div class="empty-compact"><i class="bi bi-check2-circle"></i><span>No recent events</span></div>';
      return;
    }
    container.innerHTML = events.slice(0, 6).map((event) => {
      const severity = normalizeSeverity(event.severity || event.type);
      const tone = severity === "critical" || severity === "high" ? "critical" : severity === "warning" ? "warning" : event.type === "recovery" ? "success" : "info";
      const icon = tone === "critical" ? "exclamation-octagon" : tone === "warning" ? "exclamation-triangle" : tone === "success" ? "check2-circle" : "info-circle";
      const eventTime = event.created_at || event.opened_at || event.timestamp;
      return `<article class="event-item"><span class="event-item__icon event-item__icon--${tone}"><i class="bi bi-${icon}"></i></span><span><strong>${safe(event.message || event.title || "Monitoring event")}</strong><small>${safe(event.device_name || event.device || "System")}</small></span><time datetime="${safe(eventTime)}">${safe(formatRelativeTime(eventTime))}</time></article>`;
    }).join("");
  };

  const applyDashboard = (payload) => {
    const summary = payload.summary || payload;
    const devices = asArray(payload, "devices");
    const alerts = asArray(payload, "alerts");
    const events = asArray(payload, "events");
    const total = Number(summary.total_devices ?? devices.length ?? 0);
    const online = Number(summary.online_devices ?? devices.filter((device) => normalizeStatus(device.status) === "online").length);
    const offline = Number(summary.offline_devices ?? devices.filter((device) => normalizeStatus(device.status) === "offline").length);
    const unknown = Math.max(0, total - online - offline);
    const activeAlerts = Number(summary.active_alerts ?? alerts.filter((alert) => normalizeStatus(alert.status) === "open").length);
    const critical = Number(summary.critical_alerts ?? alerts.filter((alert) => normalizeSeverity(alert.severity) === "critical" && normalizeStatus(alert.status) === "open").length);
    const health = Number(summary.availability_percent ?? (total ? (online / total) * 100 : 0));

    setText("totalDevices", total, "0");
    setText("enabledDevices", summary.enabled_devices ?? total, "0");
    setText("onlineDevices", online, "0");
    setText("offlineDevices", offline, "0");
    setText("activeAlerts", activeAlerts, "0");
    setText("criticalAlerts", critical, "0");
    setText("healthScore", total ? `${Math.round(health)}%` : "--");
    const ring = byId("healthRing");
    if (ring) ring.style.setProperty("--health", String(Math.min(100, Math.max(0, health))));
    setText("dashboardUpdatedAt", `Updated ${formatRelativeTime(payload.updated_at || new Date())}`);
    setText("onlineTrend", total ? `${Math.round((online / total) * 100)}% of inventory` : "No devices registered");
    setText("offlineTrend", offline ? "Requires attention" : "No offline devices");
    updateSidebarCounts(devices, alerts);
    renderDashboardDevices(devices);
    renderEvents(events.length ? events : alerts);
    window.NetworkMonitorCharts?.updateDashboard(payload.metrics || {}, { online, offline, unknown });
  };

  const loadDashboard = async ({ quiet = false } = {}) => {
    const button = byId("refreshDashboard");
    if (!quiet) setBusy(button, true, "Refreshing");
    try {
      const range = byId("latencyRange")?.value || state.dashboardRange;
      state.dashboardRange = range;
      const payload = await request(`/api/dashboard?range=${encodeURIComponent(range)}`);
      applyDashboard(payload);
    } catch (error) {
      renderDashboardDevices([]);
      renderEvents([]);
      if (!quiet) showToast(error.message, "danger", "Dashboard unavailable");
    } finally {
      if (!quiet) setBusy(button, false);
    }
  };

  const renderDeviceInventory = () => {
    const body = byId("deviceTableBody");
    if (!body) return;
    const query = (byId("deviceSearch")?.value || "").trim().toLowerCase();
    const status = byId("deviceStatusFilter")?.value || "all";
    const type = byId("deviceTypeFilter")?.value || "all";
    const devices = state.devices.filter((device) => {
      const haystack = [device.name, deviceAddress(device), device.location, device.type].join(" ").toLowerCase();
      return (!query || haystack.includes(query)) && (status === "all" || normalizeStatus(device.status) === status) && (type === "all" || String(device.type).toLowerCase() === type);
    });
    setText("deviceResultCount", `${devices.length} device${devices.length === 1 ? "" : "s"}`, "0 devices");
    if (!devices.length) {
      body.innerHTML = emptyRow(8, state.devices.length ? "No devices match these filters" : "No devices have been added", "hdd-network");
      return;
    }
    body.innerHTML = devices.map((device) => {
      const id = deviceId(device);
      const methods = deviceMethods(device);
      return `<tr><td><div class="device-cell"><span class="device-cell__icon"><i class="bi bi-${deviceIcon(device.type)}"></i></span><span><strong>${safe(device.name || "Unnamed device")}</strong><small>${device.enabled === false ? "Monitoring paused" : "Monitoring active"}</small></span></div></td><td><code>${safe(deviceAddress(device))}</code></td><td>${safe(device.type || "Other")}</td><td>${safe(device.location || "--")}</td><td>${statusBadge(device.status)}</td><td>${safe(formatLatency(device.latency_ms ?? device.latency))}</td><td>${safe(methods.join(", ") || "None")}</td><td><div class="row-actions"><a class="row-action" href="/devices/${encodeURIComponent(id)}" aria-label="Open device"><i class="bi bi-box-arrow-up-right"></i></a><button class="row-action" type="button" data-edit-device="${safe(id)}" aria-label="Edit device"><i class="bi bi-pencil"></i></button><button class="row-action row-action--danger" type="button" data-delete-device="${safe(id)}" aria-label="Delete device"><i class="bi bi-trash3"></i></button></div></td></tr>`;
    }).join("");
  };

  const loadDevices = async ({ quiet = false } = {}) => {
    const button = byId("refreshDevices");
    if (!quiet) setBusy(button, true, "Refreshing");
    try {
      const payload = await request("/api/devices");
      state.devices = asArray(payload, "devices");
      setText("deviceOnlineSummary", state.devices.filter((device) => normalizeStatus(device.status) === "online").length, "0");
      setText("deviceOfflineSummary", state.devices.filter((device) => normalizeStatus(device.status) === "offline").length, "0");
      setText("deviceLastUpdated", `Updated ${formatRelativeTime(payload.updated_at || new Date())}`);
      updateSidebarCounts(state.devices);
      renderDeviceInventory();
    } catch (error) {
      state.devices = [];
      renderDeviceInventory();
      if (!quiet) showToast(error.message, "danger", "Devices unavailable");
    } finally {
      if (!quiet) setBusy(button, false);
    }
  };

  const resetDeviceForm = () => {
    const form = byId("deviceForm");
    form?.reset();
    setText("deviceModalTitle", "Add device");
    if (byId("deviceId")) byId("deviceId").value = "";
    if (byId("deviceEnabled")) byId("deviceEnabled").checked = true;
    const ping = form?.querySelector('input[name="methods"][value="ping"]');
    if (ping) ping.checked = true;
  };

  const editDevice = (id) => {
    const device = state.devices.find((item) => String(deviceId(item)) === String(id));
    if (!device) return;
    resetDeviceForm();
    setText("deviceModalTitle", "Edit device");
    byId("deviceId").value = id;
    byId("deviceName").value = device.name || "";
    byId("deviceAddress").value = deviceAddress(device) || "";
    byId("deviceType").value = device.type || "";
    byId("deviceLocation").value = device.location || "";
    byId("deviceEnabled").checked = device.enabled !== false;
    const methods = new Set(deviceMethods(device));
    document.querySelectorAll('#deviceForm input[name="methods"]').forEach((input) => { input.checked = methods.has(input.value); });
    bootstrap.Modal.getOrCreateInstance(byId("deviceModal")).show();
  };

  const submitDevice = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const id = byId("deviceId").value;
    const payload = {
      name: byId("deviceName").value.trim(),
      address: byId("deviceAddress").value.trim(),
      type: byId("deviceType").value,
      location: byId("deviceLocation").value.trim(),
      methods: [...form.querySelectorAll('input[name="methods"]:checked')].map((input) => input.value),
      enabled: byId("deviceEnabled").checked
    };
    const button = byId("saveDeviceButton");
    setBusy(button, true, id ? "Updating" : "Adding");
    try {
      await request(id ? `/api/devices/${encodeURIComponent(id)}` : "/api/devices", { method: id ? "PUT" : "POST", body: JSON.stringify(payload) });
      bootstrap.Modal.getInstance(byId("deviceModal"))?.hide();
      showToast(id ? "Device updated." : "Device added to monitoring.", "success");
      await loadDevices({ quiet: true });
    } catch (error) {
      showToast(error.message, "danger", "Device not saved");
    } finally {
      setBusy(button, false);
    }
  };

  const deleteDevice = async (id) => {
    const device = state.devices.find((item) => String(deviceId(item)) === String(id));
    if (!window.confirm(`Delete ${device?.name || "this device"}? Historical data may also be removed.`)) return;
    try {
      await request(`/api/devices/${encodeURIComponent(id)}`, { method: "DELETE" });
      showToast("Device deleted.", "success");
      await loadDevices({ quiet: true });
    } catch (error) {
      showToast(error.message, "danger", "Device not deleted");
    }
  };

  const applyDeviceDetail = (payload) => {
    const device = payload.device || payload;
    const id = deviceId(device);
    setText("detailDeviceName", device.name, "Unnamed device");
    setText("detailDeviceAddress", deviceAddress(device), "Address unavailable");
    setText("detailDeviceLocation", device.location, "Location not available");
    setText("detailLastChecked", formatRelativeTime(device.last_checked));
    setText("detailMethods", deviceMethods(device).join(", "), "None");
    setText("detailLatency", formatLatency(device.latency_ms ?? device.latency));
    setText("detailPacketLoss", formatPercent(device.packet_loss));
    setText("detailUptime", device.uptime, "--");
    setText("detailAvailability", formatPercent(device.availability_percent));
    setText("detailType", device.type, "Other");
    setText("detailAddressValue", deviceAddress(device));
    setText("detailLocationValue", device.location);
    setText("detailCreatedAt", formatDateTime(device.created_at));
    setText("detailPollingInterval", device.poll_interval ? `${device.poll_interval} seconds` : "Default");
    setText("detailRecordId", id);
    const status = normalizeStatus(device.status);
    const badge = byId("detailDeviceStatus");
    if (badge) { badge.className = `status-badge status-badge--${status}`; badge.innerHTML = `<i></i>${safe(status)}`; }
    const icon = byId("deviceTypeIcon");
    if (icon) icon.innerHTML = `<i class="bi bi-${deviceIcon(device.type)}"></i>`;
    const rows = byId("deviceAlertRows");
    const alerts = asArray(payload, "alerts");
    if (rows) rows.innerHTML = alerts.length ? alerts.map((alert) => `<tr><td>${severityBadge(alert.severity)}</td><td>${safe(alert.message || alert.title)}</td><td>${safe(formatDateTime(alert.opened_at || alert.created_at))}</td><td>${statusBadge(alert.status)}</td></tr>`).join("") : emptyRow(4, "No alerts recorded for this device", "check2-circle");
    window.NetworkMonitorCharts?.updateDevice(payload.metrics || {});
  };

  const loadDeviceDetail = async ({ quiet = false } = {}) => {
    const id = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
    if (!id || id === "devices") return;
    try {
      const range = byId("deviceMetricRange")?.value || "1h";
      const payload = await request(`/api/devices/${encodeURIComponent(id)}?range=${encodeURIComponent(range)}`);
      applyDeviceDetail(payload);
    } catch (error) {
      if (!quiet) showToast(error.message, "danger", "Device unavailable");
      const rows = byId("deviceAlertRows");
      if (rows) rows.innerHTML = emptyRow(4, "Device details could not be loaded", "exclamation-circle");
    }
  };

  const renderAlerts = () => {
    const body = byId("alertsTableBody");
    if (!body) return;
    const query = (byId("alertSearch")?.value || "").trim().toLowerCase();
    const severity = byId("alertSeverityFilter")?.value || "all";
    const status = byId("alertStatusFilter")?.value || "open";
    const alerts = state.alerts.filter((alert) => {
      const haystack = [alert.message, alert.title, alert.device_name, alert.device].join(" ").toLowerCase();
      return (!query || haystack.includes(query)) && (severity === "all" || normalizeSeverity(alert.severity) === severity) && (status === "all" || normalizeStatus(alert.status) === status);
    });
    setText("alertResultCount", `${alerts.length} alert${alerts.length === 1 ? "" : "s"}`, "0 alerts");
    if (!alerts.length) {
      body.innerHTML = emptyRow(7, state.alerts.length ? "No alerts match these filters" : "No alerts have been recorded", "bell");
      return;
    }
    body.innerHTML = alerts.map((alert) => {
      const id = valueOr(alert.id, alert._id);
      return `<tr><td class="check-column"><input class="form-check-input alert-select" type="checkbox" value="${safe(id)}" aria-label="Select alert"></td><td>${severityBadge(alert.severity)}</td><td><strong>${safe(alert.device_name || alert.device || "System")}</strong></td><td>${safe(alert.message || alert.title || "Monitoring alert")}</td><td>${safe(formatRelativeTime(alert.opened_at || alert.created_at))}</td><td>${statusBadge(alert.status)}</td><td><div class="row-actions"><button class="row-action" type="button" data-view-alert="${safe(id)}" aria-label="View alert"><i class="bi bi-chevron-right"></i></button></div></td></tr>`;
    }).join("");
    updateAlertSelection();
  };

  const updateAlertSelection = () => {
    const selected = [...document.querySelectorAll(".alert-select:checked")];
    const button = byId("acknowledgeSelected");
    if (button) button.disabled = selected.length === 0;
    const all = [...document.querySelectorAll(".alert-select")];
    const master = byId("selectAllAlerts");
    if (master) { master.checked = all.length > 0 && selected.length === all.length; master.indeterminate = selected.length > 0 && selected.length < all.length; }
  };

  const applyAlertSummary = () => {
    const open = state.alerts.filter((alert) => normalizeStatus(alert.status) === "open");
    setText("alertCriticalCount", open.filter((alert) => normalizeSeverity(alert.severity) === "critical").length, "0");
    setText("alertHighCount", open.filter((alert) => normalizeSeverity(alert.severity) === "high").length, "0");
    setText("alertWarningCount", open.filter((alert) => normalizeSeverity(alert.severity) === "warning").length, "0");
    setText("alertOpenCount", open.length, "0");
    updateSidebarCounts(null, state.alerts);
  };

  const loadAlerts = async ({ quiet = false } = {}) => {
    const button = byId("refreshAlerts");
    if (!quiet) setBusy(button, true, "Refreshing");
    try {
      const payload = await request("/api/alerts");
      state.alerts = asArray(payload, "alerts");
      setText("alertsLastUpdated", `Updated ${formatRelativeTime(payload.updated_at || new Date())}`);
      applyAlertSummary();
      renderAlerts();
    } catch (error) {
      state.alerts = [];
      applyAlertSummary();
      renderAlerts();
      if (!quiet) showToast(error.message, "danger", "Alerts unavailable");
    } finally {
      if (!quiet) setBusy(button, false);
    }
  };

  const showAlert = (id) => {
    const alert = state.alerts.find((item) => String(valueOr(item.id, item._id)) === String(id));
    if (!alert) return;
    const body = byId("alertDrawerBody");
    if (!body) return;
    const alertId = valueOr(alert.id, alert._id);
    body.innerHTML = `<div class="alert-detail"><div class="alert-detail__header">${severityBadge(alert.severity)}<h3>${safe(alert.message || alert.title || "Monitoring alert")}</h3><p>${safe(alert.description || "No additional description was provided.")}</p></div><div class="alert-detail__meta"><div><span>Device</span><strong>${safe(alert.device_name || alert.device || "System")}</strong></div><div><span>Opened</span><strong>${safe(formatDateTime(alert.opened_at || alert.created_at))}</strong></div><div><span>Status</span>${statusBadge(alert.status)}</div><div><span>Rule</span><strong>${safe(alert.rule_name || "Default rule")}</strong></div><div><span>Alert ID</span><strong>${safe(alertId)}</strong></div></div><div class="alert-detail__actions"><button class="btn btn-primary flex-fill" type="button" data-ack-alert="${safe(alertId)}">Acknowledge</button><button class="btn btn-light flex-fill" type="button" data-resolve-alert="${safe(alertId)}">Resolve</button></div></div>`;
    bootstrap.Offcanvas.getOrCreateInstance(byId("alertDrawer")).show();
  };

  const updateAlertsStatus = async (ids, status) => {
    if (!ids.length) return;
    try {
      await request("/api/alerts/status", { method: "PATCH", body: JSON.stringify({ ids, status }) });
      showToast(`${ids.length} alert${ids.length === 1 ? "" : "s"} ${status}.`, "success");
      bootstrap.Offcanvas.getInstance(byId("alertDrawer"))?.hide();
      await loadAlerts({ quiet: true });
    } catch (error) {
      showToast(error.message, "danger", "Alert not updated");
    }
  };

  const setFormValues = (form, values) => {
    Object.entries(values || {}).forEach(([name, value]) => {
      const field = form.elements.namedItem(name);
      if (!field) return;
      if (field.type === "checkbox") field.checked = Boolean(value);
      else field.value = value ?? "";
    });
  };

  const serializeForm = (form) => {
    const result = {};
    [...form.elements].forEach((field) => {
      if (!field.name || field.disabled || ["submit", "button"].includes(field.type)) return;
      result[field.name] = field.type === "checkbox" ? field.checked : field.type === "number" ? Number(field.value) : field.value;
    });
    return result;
  };

  const loadSettings = async () => {
    const form = byId("settingsForm");
    if (!form) return;
    try {
      const payload = await request("/api/settings");
      state.settings = payload.settings || payload;
      setFormValues(form, state.settings);
    } catch (error) {
      showToast(error.message, "warning", "Using local defaults");
    }
  };

  const saveSettings = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const button = byId("saveSettings");
    setBusy(button, true, "Saving");
    try {
      const payload = serializeForm(form);
      await request("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
      state.settings = payload;
      showToast("Settings saved.", "success");
    } catch (error) {
      showToast(error.message, "danger", "Settings not saved");
    } finally {
      setBusy(button, false);
    }
  };

  const initializePage = () => {
    const page = document.body.dataset.page;
    if (page === "dashboard") {
      loadDashboard();
      byId("refreshDashboard")?.addEventListener("click", () => loadDashboard());
      byId("latencyRange")?.addEventListener("change", () => loadDashboard({ quiet: true }));
    }
    if (page === "devices" && byId("deviceTableBody")) {
      loadDevices();
      byId("refreshDevices")?.addEventListener("click", () => loadDevices());
      ["deviceSearch", "deviceStatusFilter", "deviceTypeFilter"].forEach((id) => byId(id)?.addEventListener(id === "deviceSearch" ? "input" : "change", renderDeviceInventory));
      byId("deviceForm")?.addEventListener("submit", submitDevice);
      byId("deviceModal")?.addEventListener("hidden.bs.modal", resetDeviceForm);
      byId("deviceTableBody")?.addEventListener("click", (event) => {
        const edit = event.target.closest("[data-edit-device]");
        const remove = event.target.closest("[data-delete-device]");
        if (edit) editDevice(edit.dataset.editDevice);
        if (remove) deleteDevice(remove.dataset.deleteDevice);
      });
      if (location.hash === "#add-device") bootstrap.Modal.getOrCreateInstance(byId("deviceModal")).show();
    } else if (page === "devices" && byId("detailDeviceName")) {
      loadDeviceDetail();
      byId("runDeviceCheck")?.addEventListener("click", async () => {
        const id = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
        const button = byId("runDeviceCheck");
        setBusy(button, true, "Checking");
        try { await request(`/api/devices/${encodeURIComponent(id)}/check`, { method: "POST" }); showToast("Monitoring check started.", "success"); window.setTimeout(() => loadDeviceDetail({ quiet: true }), 1200); }
        catch (error) { showToast(error.message, "danger", "Check not started"); }
        finally { setBusy(button, false); }
      });
      byId("deviceMetricRange")?.addEventListener("change", () => loadDeviceDetail({ quiet: true }));
    }
    if (page === "alerts") {
      loadAlerts();
      byId("refreshAlerts")?.addEventListener("click", () => loadAlerts());
      ["alertSearch", "alertSeverityFilter", "alertStatusFilter"].forEach((id) => byId(id)?.addEventListener(id === "alertSearch" ? "input" : "change", renderAlerts));
      byId("selectAllAlerts")?.addEventListener("change", (event) => { document.querySelectorAll(".alert-select").forEach((checkbox) => { checkbox.checked = event.target.checked; }); updateAlertSelection(); });
      byId("alertsTableBody")?.addEventListener("change", updateAlertSelection);
      byId("alertsTableBody")?.addEventListener("click", (event) => { const target = event.target.closest("[data-view-alert]"); if (target) showAlert(target.dataset.viewAlert); });
      byId("acknowledgeSelected")?.addEventListener("click", () => updateAlertsStatus([...document.querySelectorAll(".alert-select:checked")].map((input) => input.value), "acknowledged"));
      byId("alertDrawerBody")?.addEventListener("click", (event) => {
        const acknowledge = event.target.closest("[data-ack-alert]");
        const resolve = event.target.closest("[data-resolve-alert]");
        if (acknowledge) updateAlertsStatus([acknowledge.dataset.ackAlert], "acknowledged");
        if (resolve) updateAlertsStatus([resolve.dataset.resolveAlert], "resolved");
      });
    }
    if (page === "settings") {
      loadSettings();
      byId("settingsForm")?.addEventListener("submit", saveSettings);
      document.querySelectorAll(".settings-nav a").forEach((link) => link.addEventListener("click", () => { document.querySelectorAll(".settings-nav a").forEach((item) => item.classList.remove("active")); link.classList.add("active"); }));
    }
  };

  NetworkMonitor.request = request;
  NetworkMonitor.showToast = showToast;
  NetworkMonitor.setConnectionState = setConnectionState;
  NetworkMonitor.formatRelativeTime = formatRelativeTime;
  NetworkMonitor.refreshCurrentPage = () => {
    const page = document.body.dataset.page;
    if (page === "dashboard") loadDashboard({ quiet: true });
    if (page === "devices" && byId("deviceTableBody")) loadDevices({ quiet: true });
    if (page === "devices" && byId("detailDeviceName")) loadDeviceDetail({ quiet: true });
    if (page === "alerts") loadAlerts({ quiet: true });
  };
  NetworkMonitor.handleRealtime = (message) => {
    if (!message || typeof message !== "object") return;
    if (["device_status", "metric", "alert", "alert_updated", "dashboard"].includes(message.type)) NetworkMonitor.refreshCurrentPage();
  };

  document.addEventListener("DOMContentLoaded", () => {
    initializeCore();
    initializePage();
  });
})();
