(() => {
  "use strict";

  const socketState = {
    socket: null,
    reconnectTimer: null,
    heartbeatTimer: null,
    attempts: 0,
    stopped: false
  };

  const connectionUrl = () => {
    const explicit = document.body.dataset.websocketUrl;
    if (explicit) return explicit;
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${location.host}/ws/status`;
  };

  const setStatus = (status, detail) => window.NetworkMonitor?.setConnectionState?.(status, detail);

  const clearTimers = () => {
    window.clearTimeout(socketState.reconnectTimer);
    window.clearInterval(socketState.heartbeatTimer);
    socketState.reconnectTimer = null;
    socketState.heartbeatTimer = null;
  };

  const scheduleReconnect = () => {
    if (socketState.stopped || socketState.reconnectTimer) return;
    const delay = Math.min(30000, 1000 * (2 ** Math.min(socketState.attempts, 5))) + Math.round(Math.random() * 600);
    socketState.attempts += 1;
    setStatus("offline", `Retrying in ${Math.ceil(delay / 1000)}s`);
    socketState.reconnectTimer = window.setTimeout(() => {
      socketState.reconnectTimer = null;
      connect();
    }, delay);
  };

  const startHeartbeat = () => {
    window.clearInterval(socketState.heartbeatTimer);
    socketState.heartbeatTimer = window.setInterval(() => {
      if (socketState.socket?.readyState === WebSocket.OPEN) {
        socketState.socket.send(JSON.stringify({ type: "ping", timestamp: new Date().toISOString() }));
      }
    }, 25000);
  };

  const dispatchMessage = (message) => {
    if (message.type === "pong") return;
    window.dispatchEvent(new CustomEvent("network-monitor:realtime", { detail: message }));
    window.NetworkMonitor?.handleRealtime?.(message);

    if (message.type === "alert" && document.visibilityState === "visible") {
      const severity = String(message.alert?.severity || message.severity || "info").toLowerCase();
      const tone = ["critical", "high"].includes(severity) ? "danger" : severity === "warning" ? "warning" : "info";
      window.NetworkMonitor?.showToast?.(message.alert?.message || message.message || "A new monitoring alert was received.", tone, "Live alert");
    }
  };

  function connect() {
    if (socketState.stopped || document.body.dataset.page === "login") return;
    if (socketState.socket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(socketState.socket.readyState)) return;
    if (!location.host) {
      setStatus("offline", "WebSocket needs a web server");
      return;
    }

    setStatus("connecting", "Opening live channel");
    try {
      const socket = new WebSocket(connectionUrl());
      socketState.socket = socket;

      socket.addEventListener("open", () => {
        socketState.attempts = 0;
        setStatus("online", "WebSocket connected");
        startHeartbeat();
      });

      socket.addEventListener("message", (event) => {
        try {
          dispatchMessage(JSON.parse(event.data));
        } catch (error) {
          console.warn("Ignored malformed WebSocket message.", error);
        }
      });

      socket.addEventListener("close", () => {
        window.clearInterval(socketState.heartbeatTimer);
        if (socketState.socket === socket) socketState.socket = null;
        scheduleReconnect();
      });

      socket.addEventListener("error", () => {
        setStatus("offline", "Connection interrupted");
        socket.close();
      });
    } catch (error) {
      console.warn("Unable to create WebSocket connection.", error);
      scheduleReconnect();
    }
  }

  const stop = () => {
    socketState.stopped = true;
    clearTimers();
    socketState.socket?.close(1000, "Client stopped");
    socketState.socket = null;
  };

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && !socketState.stopped && socketState.socket?.readyState !== WebSocket.OPEN) connect();
  });
  window.addEventListener("online", connect);
  window.addEventListener("offline", () => setStatus("offline", "Browser is offline"));
  window.addEventListener("beforeunload", stop);
  document.addEventListener("DOMContentLoaded", connect);

  window.NetworkMonitorSocket = { connect, stop, get readyState() { return socketState.socket?.readyState ?? WebSocket.CLOSED; } };
})();
