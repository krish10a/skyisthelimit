// WinSkydive Content Script — Shadow-DOM-aware Interactive Indexer & Rich-Editor Actor
(() => {
  if (window.__WINSKYDIVE_CONTENT_LOADED__) return;
  window.__WINSKYDIVE_CONTENT_LOADED__ = true;

  const INTERACTIVE_SELECTOR = [
    "a[href]",
    "button",
    "input",
    "textarea",
    "select",
    '[role="button"]',
    '[role="textbox"]',
    '[role="link"]',
    '[contenteditable="true"]',
    '[contenteditable=""]',
    "[aria-label]",
  ].join(",");

  let refMap = new Map();

  function isVisible(el) {
    if (!(el instanceof Element)) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0) {
      return false;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    // Allow elements inside or near the viewport (1 viewport buffer vertically).
    const vh = window.innerHeight || 900;
    const vw = window.innerWidth || 1440;
    if (rect.bottom < -200 || rect.top > vh + 800 || rect.right < -100 || rect.left > vw + 100) {
      return false;
    }
    return true;
  }

  function collectElements(root, out) {
    let nodes;
    try {
      nodes = root.querySelectorAll(INTERACTIVE_SELECTOR);
    } catch {
      return;
    }
    for (const el of nodes) {
      out.push(el);
    }
    // Traverse open Shadow DOM roots.
    const all = root.querySelectorAll("*");
    for (const el of all) {
      if (el.shadowRoot) {
        collectElements(el.shadowRoot, out);
      }
    }
  }

  function getElementName(el) {
    const aria = el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim().slice(0, 120);
    const title = el.getAttribute("title");
    if (title && title.trim()) return title.trim().slice(0, 120);
    const label = el.labels && el.labels.length ? el.labels[0].innerText : "";
    if (label && label.trim()) return label.trim().slice(0, 120);
    const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    return text.slice(0, 120);
  }

  function isEditable(el) {
    const tag = el.tagName.toLowerCase();
    if (tag === "textarea") return true;
    if (tag === "input") {
      const t = (el.getAttribute("type") || "text").toLowerCase();
      return !["button", "submit", "reset", "checkbox", "radio", "file", "hidden", "image"].includes(t);
    }
    if (el.getAttribute("role") === "textbox") return true;
    const ce = el.getAttribute("contenteditable");
    return ce === "" || ce === "true" || el.isContentEditable;
  }

  function takeSnapshot(maxElements = 120) {
    const raw = [];
    collectElements(document, raw);

    const seen = new Set();
    const elements = [];
    refMap = new Map();
    let ref = 1;

    for (const el of raw) {
      if (seen.has(el)) continue;
      seen.add(el);
      if (!isVisible(el)) continue;

      const editable = isEditable(el);
      const tag = el.tagName.toLowerCase();
      const role = el.getAttribute("role") || tag;
      const placeholder = el.getAttribute("placeholder") || el.getAttribute("data-placeholder") || "";
      const name = getElementName(el);
      const type = el.getAttribute("type") || "";
      const rawVal = tag === "input" || tag === "textarea" ? el.value || "" : "";
      const valuePreview = String(rawVal || (editable ? el.innerText || "" : "")).replace(/\s+/g, " ").trim().slice(0, 80);

      // Skip bare non-interactive aria-label wrappers with no text or clickability.
      if (!editable && !name && !placeholder && tag !== "a" && tag !== "button" && tag !== "input") {
        continue;
      }

      refMap.set(ref, el);
      elements.push({
        ref,
        tag,
        role,
        name,
        placeholder,
        value_preview: valuePreview,
        type,
        editable,
      });

      ref += 1;
      if (elements.length >= maxElements) break;
    }

    return {
      url: location.href,
      title: document.title,
      count: elements.length,
      elements,
    };
  }

  function findTarget(params) {
    if (params.ref !== undefined && params.ref !== null) {
      const el = refMap.get(Number(params.ref));
      if (el && el.isConnected) return el;
    }
    if (params.selector) {
      const el = document.querySelector(params.selector);
      if (el) return el;
    }
    return null;
  }

  function setNativeValue(el, value) {
    const proto = el.tagName.toLowerCase() === "textarea"
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && descriptor.set) {
      descriptor.set.call(el, value);
    } else {
      el.value = value;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function typeIntoElement(el, text) {
    el.focus();
    el.click();

    const tag = el.tagName.toLowerCase();
    if (tag === "input" || tag === "textarea") {
      setNativeValue(el, text);
      return "native_input";
    }

    // Rich editor support (Gemini Quill, ChatGPT ProseMirror, WhatsApp Web, Slack).
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(el);
    selection.removeAllRanges();
    selection.addRange(range);

    let inserted = false;
    try {
      inserted = document.execCommand("insertText", false, text);
    } catch {
      inserted = false;
    }

    if (!inserted || !(el.innerText || "").trim()) {
      el.dispatchEvent(
        new InputEvent("beforeinput", {
          bubbles: true,
          cancelable: true,
          inputType: "insertText",
          data: text,
        })
      );
      el.textContent = text;
      el.dispatchEvent(
        new InputEvent("input", {
          bubbles: true,
          inputType: "insertText",
          data: text,
        })
      );
      return "input_event_fallback";
    }

    el.dispatchEvent(new Event("input", { bubbles: true }));
    return "execCommand_insertText";
  }

  function findSendButton() {
    const candidates = Array.from(document.querySelectorAll('button, [role="button"]'));
    for (const btn of candidates) {
      if (!isVisible(btn)) continue;
      if (btn.disabled || btn.getAttribute("aria-disabled") === "true") continue;
      const label = (
        (btn.getAttribute("aria-label") || "") +
        " " +
        (btn.getAttribute("title") || "") +
        " " +
        (btn.getAttribute("data-testid") || "")
      ).toLowerCase();
      if (/(send message|send prompt|submit|send\b)/.test(label) && !/cancel|stop/.test(label)) {
        return btn;
      }
    }
    return null;
  }

  function dispatchEnter(el) {
    const target = el || document.activeElement || document.body;
    const init = {
      key: "Enter",
      code: "Enter",
      keyCode: 13,
      which: 13,
      bubbles: true,
      cancelable: true,
    };
    target.dispatchEvent(new KeyboardEvent("keydown", init));
    target.dispatchEvent(new KeyboardEvent("keypress", init));
    target.dispatchEvent(new KeyboardEvent("keyup", init));
  }

  async function waitReady(selector, timeoutMs = 8000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      if (selector) {
        const el = document.querySelector(selector);
        if (el && isVisible(el)) {
          return { ok: true, ready: true, elapsed_ms: Date.now() - start, matched: selector };
        }
      } else {
        const raw = [];
        collectElements(document, raw);
        const textbox = raw.find((el) => isEditable(el) && isVisible(el));
        if (textbox) {
          return {
            ok: true,
            ready: true,
            elapsed_ms: Date.now() - start,
            matched: textbox.tagName.toLowerCase(),
          };
        }
      }
      await new Promise((r) => setTimeout(r, 150));
    }
    return { ok: true, ready: false, elapsed_ms: Date.now() - start, matched: null };
  }

  async function handleAct(params) {
    const action = params.action;
    if (action === "wait_ready") {
      return await waitReady(params.selector || null, Number(params.timeout_ms || 8000));
    }

    if (action === "press_enter") {
      const target = findTarget(params);
      if (target) target.focus();
      const sendBtn = findSendButton();
      if (sendBtn) {
        sendBtn.click();
        return { ok: true, action: "press_enter", submitted_via: "send_button" };
      }
      dispatchEnter(target);
      return { ok: true, action: "press_enter", submitted_via: "keyboard_event" };
    }

    const target = findTarget(params);
    if (!target) {
      return {
        ok: false,
        error: "ELEMENT_NOT_FOUND",
        hint: "Ref not found in current DOM snapshot; call browser_dom_snapshot to refresh refs.",
      };
    }

    target.scrollIntoView({ behavior: "instant", block: "center" });

    if (action === "focus") {
      target.focus();
      return { ok: true, action: "focus", focused: true };
    }

    if (action === "click") {
      target.focus();
      target.click();
      return { ok: true, action: "click", tag: target.tagName.toLowerCase() };
    }

    if (action === "type") {
      const text = String(params.text ?? "");
      const method = typeIntoElement(target, text);
      let submittedVia = null;
      if (params.enter) {
        await new Promise((r) => setTimeout(r, 120));
        const sendBtn = findSendButton();
        if (sendBtn) {
          sendBtn.click();
          submittedVia = "send_button";
        } else {
          dispatchEnter(target);
          submittedVia = "keyboard_event";
        }
      }
      return {
        ok: true,
        action: "type",
        method,
        chars: text.length,
        enter: !!params.enter,
        submitted_via: submittedVia,
      };
    }

    return { ok: false, error: `UNKNOWN_ACTION: ${action}` };
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === "winskydive_dom_snapshot") {
      sendResponse(takeSnapshot(Number(msg.max_elements || 120)));
      return true;
    }
    if (msg?.type === "winskydive_act") {
      handleAct(msg.params || {})
        .then(sendResponse)
        .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
      return true;
    }
    return false;
  });
})();
