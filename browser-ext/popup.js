const dot = document.getElementById("dot");
const statusEl = document.getElementById("status");
const metaEl = document.getElementById("meta");
const btn = document.getElementById("reconnect");

function render(state) {
  const on = !!state?.connected;
  dot.classList.toggle("on", on);
  statusEl.textContent = on ? "Connected" : "Disconnected";
  metaEl.textContent = state?.ws_url || "ws://127.0.0.1:18790";
}

function refresh() {
  chrome.runtime.sendMessage({ type: "get_status" }, render);
}

btn.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "reconnect" }, () => {
    setTimeout(refresh, 300);
  });
});

refresh();
