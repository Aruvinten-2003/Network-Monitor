(() => {
  "use strict";

  const charts = new Map();
  const palette = {
    primary: "#2764eb",
    primaryFill: "rgba(39, 100, 235, .10)",
    green: "#12a66a",
    red: "#e5484d",
    amber: "#e69b18",
    violet: "#7c5ce0",
    gray: "#cbd2dc",
    grid: "rgba(148, 163, 184, .16)",
    text: "#7b8798"
  };

  const chartAvailable = () => typeof window.Chart === "function";
  const getCanvas = (id) => document.getElementById(id);
  const destroy = (id) => { charts.get(id)?.destroy(); charts.delete(id); };

  const baseOptions = ({ showLegend = false, percent = false } = {}) => ({
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    animation: { duration: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 450 },
    plugins: {
      legend: { display: showLegend, position: "bottom", labels: { usePointStyle: true, boxWidth: 7, boxHeight: 7, padding: 18, color: palette.text, font: { size: 10, weight: "600" } } },
      tooltip: {
        backgroundColor: "rgba(11, 18, 32, .94)",
        titleColor: "#ffffff",
        bodyColor: "#d8e0ee",
        padding: 11,
        cornerRadius: 9,
        displayColors: true,
        callbacks: percent ? { label: (context) => `${context.dataset.label}: ${context.parsed.y ?? context.parsed}%` } : {}
      }
    },
    scales: {
      x: { grid: { display: false }, border: { display: false }, ticks: { color: palette.text, maxTicksLimit: 8, maxRotation: 0, font: { size: 10 } } },
      y: { beginAtZero: true, grid: { color: palette.grid, drawTicks: false }, border: { display: false }, ticks: { color: palette.text, padding: 9, font: { size: 10 }, callback: (value) => percent ? `${value}%` : `${value} ms` } }
    }
  });

  const normalizeSeries = (source, valueKeys = ["value", "latency_ms", "latency"]) => {
    if (!source) return { labels: [], values: [] };
    if (Array.isArray(source.labels) && Array.isArray(source.values)) return { labels: source.labels, values: source.values };
    if (!Array.isArray(source)) return { labels: [], values: [] };
    const labels = source.map((point, index) => {
      if (typeof point !== "object") return String(index + 1);
      const raw = point.timestamp || point.time || point.created_at;
      if (!raw) return String(index + 1);
      const date = new Date(raw);
      return Number.isNaN(date.getTime()) ? String(raw) : new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" }).format(date);
    });
    const values = source.map((point) => {
      if (typeof point === "number") return point;
      const key = valueKeys.find((candidate) => point?.[candidate] !== undefined);
      return key ? Number(point[key]) : null;
    });
    return { labels, values };
  };

  const ensureLabels = (series) => series.labels.length ? series : { labels: ["No data"], values: [null] };

  const updateLatencyChart = (metrics) => {
    const id = "latencyChart";
    const canvas = getCanvas(id);
    if (!canvas || !chartAvailable()) return;
    const series = ensureLabels(normalizeSeries(metrics.latency || metrics.average_latency || metrics));
    const existing = charts.get(id);
    if (existing) {
      existing.data.labels = series.labels;
      existing.data.datasets[0].data = series.values;
      existing.update();
      return;
    }
    const context = canvas.getContext("2d");
    const gradient = context.createLinearGradient(0, 0, 0, canvas.parentElement?.clientHeight || 280);
    gradient.addColorStop(0, "rgba(39, 100, 235, .27)");
    gradient.addColorStop(1, "rgba(39, 100, 235, 0)");
    charts.set(id, new Chart(context, {
      type: "line",
      data: { labels: series.labels, datasets: [{ label: "Average latency", data: series.values, borderColor: palette.primary, backgroundColor: gradient, borderWidth: 2.2, pointRadius: 0, pointHoverRadius: 4, pointBackgroundColor: palette.primary, pointBorderColor: "#fff", pointBorderWidth: 2, fill: true, tension: .36, spanGaps: true }] },
      options: baseOptions()
    }));
  };

  const updateAvailabilityChart = (summary) => {
    const id = "availabilityChart";
    const canvas = getCanvas(id);
    if (!canvas || !chartAvailable()) return;
    const data = [Number(summary.online || 0), Number(summary.offline || 0), Number(summary.unknown || 0)];
    const existing = charts.get(id);
    if (existing) { existing.data.datasets[0].data = data; existing.update(); return; }
    charts.set(id, new Chart(canvas, {
      type: "doughnut",
      data: { labels: ["Online", "Offline", "Unknown"], datasets: [{ data, backgroundColor: [palette.green, palette.red, palette.gray], borderColor: "#ffffff", borderWidth: 5, hoverOffset: 4 }] },
      options: { responsive: true, maintainAspectRatio: false, cutout: "72%", animation: { duration: 450 }, plugins: { legend: { display: false }, tooltip: { backgroundColor: "rgba(11,18,32,.94)", padding: 10, cornerRadius: 8 } } }
    }));
  };

  const updateDeviceChart = (metrics) => {
    const id = "deviceMetricChart";
    const canvas = getCanvas(id);
    if (!canvas || !chartAvailable()) return;
    const latency = ensureLabels(normalizeSeries(metrics.latency || metrics));
    const packetLoss = normalizeSeries(metrics.packet_loss, ["value", "packet_loss", "percent"]);
    const lossValues = packetLoss.values.length ? packetLoss.values : latency.labels.map(() => null);
    const existing = charts.get(id);
    if (existing) {
      existing.data.labels = latency.labels;
      existing.data.datasets[0].data = latency.values;
      existing.data.datasets[1].data = lossValues;
      existing.update();
      return;
    }
    charts.set(id, new Chart(canvas, {
      type: "line",
      data: {
        labels: latency.labels,
        datasets: [
          { label: "Latency", data: latency.values, yAxisID: "y", borderColor: palette.primary, backgroundColor: palette.primaryFill, borderWidth: 2.2, pointRadius: 0, pointHoverRadius: 4, fill: true, tension: .35, spanGaps: true },
          { label: "Packet loss", data: lossValues, yAxisID: "loss", borderColor: palette.red, backgroundColor: "transparent", borderWidth: 1.8, borderDash: [5, 4], pointRadius: 0, pointHoverRadius: 4, tension: .3, spanGaps: true }
        ]
      },
      options: {
        ...baseOptions({ showLegend: true }),
        scales: {
          x: { grid: { display: false }, border: { display: false }, ticks: { color: palette.text, maxTicksLimit: 8, maxRotation: 0, font: { size: 10 } } },
          y: { beginAtZero: true, position: "left", grid: { color: palette.grid, drawTicks: false }, border: { display: false }, ticks: { color: palette.text, padding: 9, callback: (value) => `${value} ms`, font: { size: 10 } } },
          loss: { beginAtZero: true, suggestedMax: 100, position: "right", grid: { display: false }, border: { display: false }, ticks: { color: palette.text, padding: 9, callback: (value) => `${value}%`, font: { size: 10 } } }
        }
      }
    }));
  };

  window.addEventListener("resize", () => charts.forEach((chart) => chart.resize()));
  window.NetworkMonitorCharts = {
    updateDashboard(metrics = {}, summary = {}) { updateLatencyChart(metrics); updateAvailabilityChart(summary); },
    updateDevice(metrics = {}) { updateDeviceChart(metrics); },
    destroy
  };
})();
