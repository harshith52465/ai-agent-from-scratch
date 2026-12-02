"use strict";
// Chat UI for the agent backend. No framework and no build step.
//
// SECURITY NOTE: everything the model says may contain text from the open web, so it
// is UNTRUSTED. We never put it into the page with innerHTML. Replies are turned into
// DOM nodes with textContent, and links are only created for http(s) addresses.

const els = {
  messages: document.getElementById("messages"),
  composer: document.getElementById("composer"),
  input: document.getElementById("input"),
  send: document.getElementById("send"),
  newChat: document.getElementById("new-chat"),
  changeKey: document.getElementById("change-key"),
  keyPanel: document.getElementById("key-panel"),
  keyForm: document.getElementById("key-form"),
  keyInput: document.getElementById("key-input"),
};

// ---- state -------------------------------------------------------------
// The API key lives in sessionStorage: it is gone when the tab closes, and it is
// never sent anywhere except to this server. (localStorage would keep it forever.)
const store = {
  get(k) { try { return sessionStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { sessionStorage.setItem(k, v); } catch { /* storage blocked: keep in memory only */ } },
  del(k) { try { sessionStorage.removeItem(k); } catch { /* ignore */ } },
};
let apiKey = store.get("agent_api_key") || "";
let conversationId = null;   // the server creates it on the first message
let busy = false;

// ---- safe rendering ----------------------------------------------------
const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))|(https?:\/\/[^\s<>)\]]+)/g;

function makeLink(url, label) {
  const a = document.createElement("a");
  a.textContent = label;
  a.href = url;                       // the patterns above only allow http:// or https://
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function appendInline(parent, text) {
  let last = 0;
  let m;
  INLINE.lastIndex = 0;
  while ((m = INLINE.exec(text)) !== null) {
    if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
    let token = m[0];
    if (m[1]) {
      const c = document.createElement("code");
      c.textContent = token.slice(1, -1);
      parent.appendChild(c);
    } else if (m[2]) {
      const s = document.createElement("strong");
      s.textContent = token.slice(2, -2);
      parent.appendChild(s);
    } else if (m[3]) {
      const parts = token.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
      parent.appendChild(makeLink(parts[2], parts[1]));
    } else {
      token = token.replace(/[.,;:!?]+$/, "");   // trailing punctuation is not part of the link
      parent.appendChild(makeLink(token, token));
      INLINE.lastIndex = m.index + token.length;
    }
    last = m.index + token.length;
  }
  if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
}

const SEPARATOR_ROW = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function isTableStart(lines, i) {
  return lines[i].trim().startsWith("|") && i + 1 < lines.length && SEPARATOR_ROW.test(lines[i + 1]);
}

function splitRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

function buildTable(rows) {
  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  const table = document.createElement("table");
  const head = document.createElement("tr");
  splitRow(rows[0]).forEach((cell) => {
    const th = document.createElement("th");
    appendInline(th, cell);
    head.appendChild(th);
  });
  table.appendChild(head);
  rows.slice(2).forEach((row) => {
    const tr = document.createElement("tr");
    splitRow(row).forEach((cell) => {
      const td = document.createElement("td");
      appendInline(td, cell);
      tr.appendChild(td);
    });
    table.appendChild(tr);
  });
  wrap.appendChild(table);
  return wrap;
}

function renderBlocks(text, frag) {
  const lines = text.split("\n");
  let list = null;
  let para = [];

  const flushPara = () => {
    if (!para.length) return;
    const p = document.createElement("p");
    para.forEach((ln, idx) => {
      if (idx) p.appendChild(document.createElement("br"));
      appendInline(p, ln);
    });
    frag.appendChild(p);
    para = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trimEnd();

    if (isTableStart(lines, i)) {
      flushPara();
      list = null;
      const rows = [];
      let j = i;
      while (j < lines.length && lines[j].trim().startsWith("|")) rows.push(lines[j++]);
      frag.appendChild(buildTable(rows));
      i = j - 1;
      continue;
    }

    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    const heading = line.match(/^#{1,6}\s+(.*)$/);

    if (bullet || numbered) {
      flushPara();
      const tag = bullet ? "ul" : "ol";
      if (!list || list.tagName.toLowerCase() !== tag) {
        list = document.createElement(tag);
        frag.appendChild(list);
      }
      const li = document.createElement("li");
      appendInline(li, (bullet || numbered)[1]);
      list.appendChild(li);
      continue;
    }

    list = null;
    if (heading) {
      flushPara();
      const p = document.createElement("p");
      const strong = document.createElement("strong");
      appendInline(strong, heading[1]);
      p.appendChild(strong);
      frag.appendChild(p);
    } else if (line.trim() === "") {
      flushPara();
    } else {
      para.push(line);
    }
  }
  flushPara();
}

function renderMarkdown(text) {
  const frag = document.createDocumentFragment();
  text.split("```").forEach((part, i) => {
    if (i % 2 === 1) {                       // odd pieces are inside a ``` code fence
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = part.replace(/^[A-Za-z0-9_+-]*\n/, "").replace(/\n$/, "");
      pre.appendChild(code);
      frag.appendChild(pre);
    } else {
      renderBlocks(part, frag);
    }
  });
  return frag;
}

// ---- chat rows -----------------------------------------------------------
function makeRow(role, content) {
  const row = document.createElement("div");
  row.className = `msg ${role}`;
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.appendChild(content);
  row.appendChild(bubble);
  return row;
}

function addRow(role, content) {
  const row = makeRow(role, content);
  els.messages.appendChild(row);
  els.messages.scrollTop = els.messages.scrollHeight;
  return row;
}

function makeThinking() {
  const dots = document.createElement("span");
  dots.className = "dots";
  dots.setAttribute("role", "status");
  dots.setAttribute("aria-label", "The agent is working");
  for (let i = 0; i < 3; i++) dots.appendChild(document.createElement("span"));
  return dots;
}

function showError(row, message) {
  row.replaceWith(makeRow("error", document.createTextNode(message)));
  els.messages.scrollTop = els.messages.scrollHeight;
}

function setBusy(value) {
  busy = value;
  els.send.disabled = value;
}

function openKeyPanel() {
  els.keyPanel.hidden = false;
  els.keyInput.focus();
}

// ---- talking to the backend ------------------------------------------
function describeFailure(res, data) {
  switch (res.status) {
    case 401:
      apiKey = "";
      store.del("agent_api_key");
      openKeyPanel();
      return "The server rejected your API key. Please enter it again.";
    case 404:
      conversationId = null;
      return "That conversation was not found, so I started a new one. Please send your message again.";
    case 422:
      return "The message was not accepted (it must be 1 to 4000 characters).";
    case 429: {
      const wait = res.headers.get("Retry-After");
      return `Rate limit reached. Please try again${wait ? ` in about ${wait} seconds` : " shortly"}.`;
    }
    case 503:
      return "The server is busy or the database is unavailable. Please try again shortly.";
    default:
      return `Something went wrong on the server (error ${res.status}).`;
  }
}

async function sendMessage(text) {
  setBusy(true);
  addRow("user", document.createTextNode(text));
  const thinking = addRow("assistant", makeThinking());

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 120000);   // agent runs can take a while
  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-API-Key": apiKey },
      body: JSON.stringify({ message: text, conversation_id: conversationId }),
      signal: controller.signal,
    });
    let data = null;
    try { data = await res.json(); } catch { /* the body was not JSON */ }

    if (res.ok && data && typeof data.reply === "string") {
      conversationId = data.conversation_id;
      thinking.replaceWith(makeRow("assistant", renderMarkdown(data.reply)));
      els.messages.scrollTop = els.messages.scrollHeight;
    } else {
      showError(thinking, describeFailure(res, data));
    }
  } catch (err) {
    showError(
      thinking,
      err && err.name === "AbortError"
        ? "The agent took longer than 2 minutes. Try a simpler request."
        : "Cannot reach the server. Is it running?"
    );
  } finally {
    clearTimeout(timer);
    setBusy(false);
    els.input.focus();
  }
}

// ---- events ------------------------------------------------------------
function submitMessage() {
  const text = els.input.value.trim();
  if (!text || busy) return;
  if (!apiKey) {
    openKeyPanel();
    return;
  }
  els.input.value = "";
  els.input.style.height = "auto";
  sendMessage(text);
}

els.composer.addEventListener("submit", (e) => {
  e.preventDefault();
  submitMessage();
});

els.input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    submitMessage();
  }
});

els.input.addEventListener("input", () => {
  els.input.style.height = "auto";
  els.input.style.height = `${Math.min(els.input.scrollHeight, 200)}px`;
});

els.keyForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const value = els.keyInput.value.trim();
  if (!value) return;
  apiKey = value;
  store.set("agent_api_key", value);
  els.keyInput.value = "";
  els.keyPanel.hidden = true;
  els.input.focus();
});

els.changeKey.addEventListener("click", openKeyPanel);

els.newChat.addEventListener("click", () => {
  if (busy) return;
  conversationId = null;
  els.messages.replaceChildren();
  showWelcome();
  els.input.focus();
});

function showWelcome() {
  addRow(
    "assistant",
    document.createTextNode("Hi! Ask me anything. I can search the web, run Python code in a sandbox, and do math.")
  );
}

// ---- start ---------------------------------------------------------------
showWelcome();
if (!apiKey) openKeyPanel();
