const state = { mode: "login", user: null, conversations: [], activeId: null, sending: false };

const $ = (selector) => document.querySelector(selector);
const authView = $("#authView");
const appView = $("#appView");
const authForm = $("#authForm");
const messageForm = $("#messageForm");

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Что-то пошло не так");
  return data;
}

function setAuthMode(mode) {
  state.mode = mode;
  const registering = mode === "register";
  $("#authTitle").textContent = registering ? "Создать аккаунт" : "Вход в аккаунт";
  $("#authLead").textContent = registering
    ? "Ваши диалоги будут доступны только вам."
    : "Продолжите свои диалоги с того места, где остановились.";
  $("#authSubmit").textContent = registering ? "Зарегистрироваться" : "Войти";
  $("#authSwitch").textContent = registering
    ? "Уже есть аккаунт? Войти"
    : "Нет аккаунта? Зарегистрироваться";
  $("#password").autocomplete = registering ? "new-password" : "current-password";
  $("#authError").textContent = "";
}

function showAuth() {
  appView.classList.add("hidden");
  authView.classList.remove("hidden");
  state.user = null;
}

async function showApp(user) {
  state.user = user;
  $("#userEmail").textContent = user.email;
  $("#userInitial").textContent = user.email.charAt(0).toUpperCase();
  authView.classList.add("hidden");
  appView.classList.remove("hidden");
  await loadConversations();
}

function renderConversationList() {
  const list = $("#conversationList");
  list.replaceChildren();
  for (const conversation of state.conversations) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `conversation-item${conversation.id === state.activeId ? " active" : ""}`;
    button.textContent = conversation.title;
    button.title = conversation.title;
    button.addEventListener("click", () => openConversation(conversation.id));
    list.append(button);
  }
}

function emptyMessages() {
  $("#messages").innerHTML = `<section class="empty-state"><div class="empty-icon">✦</div><h2>С чего начнём?</h2><p>Задайте вопрос или поделитесь идеей.</p></section>`;
}

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

function safeLinkUrl(value) {
  try {
    const url = new URL(value, window.location.origin);
    return ["http:", "https:", "mailto:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function renderInlineMarkdown(source) {
  const tokens = [];
  const keep = (html) => {
    const index = tokens.push(html) - 1;
    return `\uE000${index}\uE001`;
  };

  let value = source.replace(/`([^`\n]+)`/g, (_, code) => keep(`<code>${escapeHtml(code)}</code>`));
  value = value.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (_, label, href) => {
    const safeHref = safeLinkUrl(href);
    if (!safeHref) return `${label} (${href})`;
    return keep(`<a href="${escapeHtml(safeHref)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`);
  });

  value = escapeHtml(value)
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/__([^_\n]+)__/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/_([^_\n]+)_/g, "<em>$1</em>");

  return value.replace(/\uE000(\d+)\uE001/g, (_, index) => tokens[Number(index)] || "");
}

function normalizeMarkdownStructure(source) {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  let insideFence = false;

  return lines.map((line) => {
    const fenceCandidate = line.replace(/\\`/g, "`");
    const openingFence = fenceCandidate.match(/^\s*```([\w.+-]+)?`?\\?\s*$/);
    const closingFence = fenceCandidate.match(/^\s*```\\?\s*$/);

    if (!insideFence && openingFence) {
      insideFence = true;
      return `\`\`\`${openingFence[1] || ""}`;
    }

    if (insideFence && closingFence) {
      insideFence = false;
      return "```";
    }

    if (!insideFence && /^\s*\\+(?:---+|\*\*\*+|___+)\s*$/.test(line)) {
      return line.replace(/\\+/, "");
    }

    if (insideFence && /^\s*[{}]\\+\s*$/.test(line)) {
      return line.replace(/\\+\s*$/, "");
    }

    return line;
  }).join("\n");
}

function splitMarkdownTableRow(line) {
  let value = line.trim();
  const hasBarePipe = /(^|[^\\])\|/.test(value);

  if (!hasBarePipe && value.includes("\\|")) {
    value = value.replace(/\\\|/g, "|");
  } else {
    value = value.replace(/\\\|/g, "\uE002");
  }

  if (!value.includes("|")) return null;
  if (value.startsWith("|")) value = value.slice(1);
  if (value.endsWith("|")) value = value.slice(0, -1);

  const cells = value.split("|").map((cell) => cell.replace(/\uE002/g, "|").trim());
  return cells.length >= 2 ? cells : null;
}

function isMarkdownTableSeparator(cells) {
  return cells?.every((cell) => /^:?-{3,}:?$/.test(cell));
}

function renderMarkdown(source) {
  const lines = normalizeMarkdownStructure(source).split("\n");
  const output = [];
  let paragraph = [];
  let listType = null;
  let listItems = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    output.push(`<p>${paragraph.map(renderInlineMarkdown).join("<br>")}</p>`);
    paragraph = [];
  };
  const flushList = () => {
    if (!listType) return;
    output.push(`<${listType}>${listItems.map((item) => `<li>${renderInlineMarkdown(item)}</li>`).join("")}</${listType}>`);
    listType = null;
    listItems = [];
  };

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const fence = line.match(/^```[^`]*$/);
    if (fence) {
      flushParagraph();
      flushList();
      const code = [];
      index += 1;
      while (index < lines.length && !/^```\s*$/.test(lines[index])) {
        code.push(lines[index]);
        index += 1;
      }
      output.push(`<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`);
      continue;
    }

    const tableHeader = splitMarkdownTableRow(line);
    const tableSeparator = index + 1 < lines.length
      ? splitMarkdownTableRow(lines[index + 1])
      : null;
    if (tableHeader && tableSeparator
        && tableHeader.length === tableSeparator.length
        && isMarkdownTableSeparator(tableSeparator)) {
      flushParagraph();
      flushList();
      const rows = [];
      index += 2;
      while (index < lines.length) {
        const row = splitMarkdownTableRow(lines[index]);
        if (!row || row.length !== tableHeader.length) break;
        rows.push(row);
        index += 1;
      }
      index -= 1;
      output.push(
        `<div class="markdown-table-wrap"><table><thead><tr>${tableHeader.map((cell) => `<th>${renderInlineMarkdown(cell)}</th>`).join("")}</tr></thead>`
        + `<tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${renderInlineMarkdown(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`,
      );
      continue;
    }

    const heading = line.match(/^(#{1,6})\s+(.+)$/);
    if (heading) {
      flushParagraph();
      flushList();
      const level = heading[1].length;
      output.push(`<h${level}>${renderInlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }

    if (/^\s*(?:---+|\*\*\*+|___+)\s*$/.test(line)) {
      flushParagraph();
      flushList();
      output.push("<hr>");
      continue;
    }

    const unorderedItem = line.match(/^\s*[-+*]\s+(.+)$/);
    const orderedItem = line.match(/^\s*\d+[.)]\s+(.+)$/);
    if (unorderedItem || orderedItem) {
      flushParagraph();
      const nextType = unorderedItem ? "ul" : "ol";
      if (listType && listType !== nextType) flushList();
      listType = nextType;
      listItems.push((unorderedItem || orderedItem)[1]);
      continue;
    }

    if (!line.trim()) {
      flushParagraph();
      flushList();
      continue;
    }

    flushList();
    paragraph.push(line);
  }

  flushParagraph();
  flushList();
  return output.join("");
}

function sanitizeMarkdownHtml(html) {
  const allowedTags = new Set(["A", "BR", "CODE", "DIV", "EM", "H1", "H2", "H3", "H4", "H5", "H6", "HR", "LI", "OL", "P", "PRE", "STRONG", "TABLE", "TBODY", "TD", "TH", "THEAD", "TR", "UL"]);
  const parsed = new DOMParser().parseFromString(`<div>${html}</div>`, "text/html");
  const root = parsed.body.firstElementChild;

  for (const element of [...root.querySelectorAll("*")]) {
    if (!allowedTags.has(element.tagName)) {
      element.replaceWith(parsed.createTextNode(element.textContent || ""));
      continue;
    }

    for (const attribute of [...element.attributes]) {
      const allowedClass = element.tagName === "DIV"
        && attribute.name === "class"
        && attribute.value === "markdown-table-wrap";
      if (!allowedClass && (element.tagName !== "A" || !["href", "target", "rel"].includes(attribute.name))) {
        element.removeAttribute(attribute.name);
      }
    }

    if (element.tagName === "A") {
      const href = safeLinkUrl(element.getAttribute("href") || "");
      if (!href) {
        element.replaceWith(parsed.createTextNode(element.textContent || ""));
        continue;
      }
      element.setAttribute("href", href);
      element.setAttribute("target", "_blank");
      element.setAttribute("rel", "noopener noreferrer");
    }
  }

  const fragment = document.createDocumentFragment();
  for (const node of [...root.childNodes]) fragment.append(document.importNode(node, true));
  return fragment;
}

function appendMessage(role, content, pending = false) {
  const container = $("#messages");
  container.querySelector(".empty-state")?.remove();
  const article = document.createElement("article");
  article.className = `message ${role}${pending ? " pending" : ""}`;
  const avatar = document.createElement("span");
  avatar.className = "message-avatar";
  avatar.textContent = role === "user" ? state.user.email.charAt(0).toUpperCase() : "C";
  const body = document.createElement("div");
  body.className = `message-content${pending ? " typing" : ""}`;
  const label = document.createElement("span");
  label.className = "message-label";
  label.textContent = role === "user" ? "Вы" : "Clarity";
  body.append(label);
  if (role === "assistant" && !pending) {
    const markdown = document.createElement("div");
    markdown.className = "markdown-body";
    markdown.append(sanitizeMarkdownHtml(renderMarkdown(content)));
    body.append(markdown);
  } else {
    const plainText = document.createElement("div");
    plainText.className = "plain-message";
    plainText.textContent = content;
    body.append(plainText);
  }
  article.append(avatar, body);
  container.append(article);
  container.scrollTop = container.scrollHeight;
  return article;
}

async function loadConversations() {
  state.conversations = await api("/api/conversations");
  renderConversationList();
  if (state.conversations.length) await openConversation(state.conversations[0].id);
  else await newConversation();
}

async function newConversation() {
  closeRename();
  if (state.sending) return;
  const conversation = await api("/api/conversations", { method: "POST" });
  state.conversations.unshift(conversation);
  state.activeId = conversation.id;
  $("#chatTitle").textContent = conversation.title;
  emptyMessages();
  renderConversationList();
  $("#messageInput").focus();
}

async function openConversation(id) {
  closeRename();
  if (state.sending) return;
  const conversation = await api(`/api/conversations/${id}`);
  state.activeId = id;
  $("#chatTitle").textContent = conversation.title;
  $("#messages").replaceChildren();
  if (!conversation.messages.length) emptyMessages();
  else conversation.messages.forEach((message) => appendMessage(message.role, message.content));
  renderConversationList();
}

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("#authSubmit");
  button.disabled = true;
  $("#authError").textContent = "";
  try {
    const user = await api(`/api/auth/${state.mode}`, {
      method: "POST",
      body: JSON.stringify({ email: $("#email").value, password: $("#password").value }),
    });
    authForm.reset();
    await showApp(user);
  } catch (error) {
    $("#authError").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$("#authSwitch").addEventListener("click", () => setAuthMode(state.mode === "login" ? "register" : "login"));
$("#newChat").addEventListener("click", newConversation);
$("#logout").addEventListener("click", async () => { await api("/api/auth/logout", { method: "POST" }); showAuth(); });
function closeRename() {
  $("#renameForm").classList.add("hidden");
  $("#renameChat").classList.remove("hidden");
  $("#chatTitle").classList.remove("hidden");
  $("#renameError").textContent = "";
}

$("#renameChat").addEventListener("click", () => {
  if (!state.activeId || state.sending) return;
  const current = state.conversations.find((conversation) => conversation.id === state.activeId);
  $("#renameInput").value = current?.title || "";
  $("#renameForm").dataset.conversationId = state.activeId;
  $("#renameForm").classList.remove("hidden");
  $("#renameChat").classList.add("hidden");
  $("#chatTitle").classList.add("hidden");
  $("#renameInput").focus();
  $("#renameInput").select();
});
$("#cancelRename").addEventListener("click", closeRename);
$("#renameForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const id = Number(event.currentTarget.dataset.conversationId);
  const title = $("#renameInput").value.trim();
  if (!title || title.length > 60) {
    $("#renameError").textContent = "Введите название от 1 до 60 символов.";
    return;
  }
  try {
    const updated = await api(`/api/conversations/${id}`, {
      method: "PATCH", body: JSON.stringify({ title }),
    });
    const item = state.conversations.find((conversation) => conversation.id === id);
    if (item) item.title = updated.title;
    if (state.activeId === id) $("#chatTitle").textContent = updated.title;
    renderConversationList();
    closeRename();
  } catch (error) {
    $("#renameError").textContent = error.message;
  }
});
$("#deleteChat").addEventListener("click", async () => {
  if (!state.activeId || state.sending) return;
  const current = state.conversations.find((conversation) => conversation.id === state.activeId);
  const label = current?.title || "этот диалог";
  if (!window.confirm(`Удалить «${label}»? Историю нельзя будет восстановить.`)) return;
  await api(`/api/conversations/${state.activeId}`, { method: "DELETE" });
  state.conversations = state.conversations.filter((conversation) => conversation.id !== state.activeId);
  state.activeId = null;
  if (state.conversations.length) await openConversation(state.conversations[0].id);
  else await newConversation();
});

messageForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("#messageInput");
  const content = input.value.trim();
  if (!content || state.sending || !state.activeId) return;
  state.sending = true;
  $("#sendMessage").disabled = true;
  input.value = "";
  input.style.height = "auto";
  appendMessage("user", content);
  const activeConversation = state.conversations.find((conversation) => conversation.id === state.activeId);
  if (activeConversation?.title === "Новый диалог") {
    activeConversation.title = content.replace(/\s+/g, " ").slice(0, 60);
    $("#chatTitle").textContent = activeConversation.title;
    renderConversationList();
  }
  const pending = appendMessage("assistant", "Думаю…", true);
  try {
    const result = await api(`/api/conversations/${state.activeId}/messages`, {
      method: "POST", body: JSON.stringify({ content }),
    });
    pending.remove();
    appendMessage("assistant", result.message.content);
    $("#chatTitle").textContent = result.title;
    const item = state.conversations.find((conversation) => conversation.id === state.activeId);
    if (item) item.title = result.title;
    renderConversationList();
  } catch (error) {
    pending.remove();
    appendMessage("assistant", error.message);
  } finally {
    state.sending = false;
    $("#sendMessage").disabled = false;
    input.focus();
  }
});

$("#messageInput").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); messageForm.requestSubmit(); }
});
$("#messageInput").addEventListener("input", (event) => {
  event.target.style.height = "auto";
  event.target.style.height = `${Math.min(event.target.scrollHeight, 160)}px`;
});

(async function boot() {
  try { await showApp(await api("/api/auth/me")); }
  catch { showAuth(); }
})();
