
"use strict";

const byId = id => document.getElementById(id);
const clock = new Intl.DateTimeFormat("ru-RU", {timeZone: "Europe/Moscow", timeStyle: "medium"});
const date = new Intl.DateTimeFormat("ru-RU", {timeZone: "Europe/Moscow", dateStyle: "short", timeStyle: "short"});
const moscowInput = new Intl.DateTimeFormat("sv-SE", {timeZone: "Europe/Moscow", dateStyle: "short", timeStyle: "short"});
const stages = {pending: "Ждёт приёма", accepted: "Принята в работу", done: "Выполнена"};
const severities = {warning: "Предупреждение", high: "Высокий приоритет", critical: "Критический приоритет"};
const panels = {chat: "viewChat", shift: "viewShift", qa: "viewQA"};
const taskForm = byId("task-form");
let user;
let tab = "chat";
let room = "general";
let peer = "";
let tasks = [];
let revision = 0;
let reading = false;
let busy = false;
let rendered = "";

function el(tag, text = "", css = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = css;
  return node;
}

function inform(message = "") {
  const notice = byId("notice");
  notice.textContent = message;
  notice.hidden = !message;
}
function member(id) {
  return user?.members[id] || id;
}

async function api(path, body) {
  const headers = {};
  if (user && path !== "me" && path !== "login") headers["X-R135-Actor"] = user.user;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const request = body === undefined ? {headers} : {headers, method: "POST", body: JSON.stringify(body)};
  const response = await fetch("../api/" + path, request);
  if (!response.headers.get("Content-Type")?.includes("application/json")) throw new Error("Сервер временно недоступен.");
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.error), {status: response.status, code: data.code});
  return data;
}

function drawer(open) {
  document.body.classList.toggle("sidebar-open", open);
  byId("open-menu").setAttribute("aria-expanded", String(open));
}
function selectTab(name) {
  tab = name;
  rendered = "";
  for (const [key, id] of Object.entries(panels)) byId(id).classList.toggle("active", key === tab);
  for (const button of document.querySelectorAll("[data-tab]")) {
    button.classList.toggle("active", button.dataset.tab === tab);
    button.setAttribute("aria-pressed", String(button.dataset.tab === tab));
  }
  drawer(false);
  return refresh(true);
}
function selectChat(nextRoom, nextPeer = "") {
  room = nextRoom;
  peer = nextPeer;
  const title = room === "direct" ? member(peer) : document.querySelector('[data-room="' + room + '"]').textContent;
  byId("chatTitle").textContent = title;
  for (const button of document.querySelectorAll("[data-room], [data-peer]")) {
    const active = room === "direct" ? button.dataset.peer === peer : button.dataset.room === room;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  }
  byId("chatFeed").replaceChildren();
  return selectTab("chat");
}
function replaceSession(next) {
  revision += 1;
  reading = false;
  rendered = "";
  tasks = [];
  user = next;
  byId("workspace").hidden = !user;
  byId("header-actions").hidden = !user;
  byId("login-view").hidden = Boolean(user);
  byId("open-menu").hidden = !user;
  byId("chatFeed").replaceChildren();
  byId("tasksListContainer").replaceChildren();
  byId("incident-dialog").close();
  byId("export-dialog").close();
  byId("export-text").textContent = "";
  if (!user) {
    taskForm.reset();
    byId("chat-form").reset();
    byId("incident-form").reset();
    drawer(false);
    return;
  }
  byId("identity").textContent = member(user.user);
  byId("sender").textContent = "Отправитель: " + member(user.user);
  byId("transport").textContent = location.protocol === "https:" ? "Подключение по HTTPS" : "Локальное подключение по HTTP";
  const peers = Object.keys(user.members).filter(id => id !== user.user).sort((a, b) => member(a).localeCompare(member(b)));
  const previous = taskForm.elements.recipient.value;
  taskForm.elements.recipient.replaceChildren(new Option("Выберите получателя", ""), ...peers.map(id => new Option(member(id), id)));
  if (peers.includes(previous)) taskForm.elements.recipient.value = previous;
  byId("people").replaceChildren(...peers.map(id => {
    const button = el("button", member(id), "nav-item");
    button.type = "button";
    button.dataset.peer = id;
    button.addEventListener("click", () => selectChat("direct", id));
    return button;
  }));
  setTimeIfEmpty();
}

function setTimeIfEmpty() {
  const field = taskForm.elements.event_at;
  if (!field.value) field.value = moscowInput.format(new Date()).replace(" ", "T");
}

async function handleError(error) {
  if (error.code === "session_changed") {
    try {
      replaceSession(await api("me"));
      await selectChat("general");
      inform("Учётная запись сменилась. Проверьте отправителя и получателя.");
      return;
    } catch (sessionError) {
      error = sessionError;
    }
  }
  if (error.status === 401) replaceSession(undefined);
  inform(error.message || "Действие не выполнено.");
}

async function action(button, callback) {
  if (busy) return;
  busy = true;
  if (button) button.disabled = true;
  inform();
  try {
    await callback();
  } catch (error) {
    await handleError(error);
  } finally {
    busy = false;
    if (button) button.disabled = false;
  }
}

function renderChat(messages) {
  const feed = byId("chatFeed");
  const atBottom = !feed.childElementCount || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 60;
  const children = messages.map(message => {
    const own = message.sender === user.user;
    const row = el("article", "", "msg-row " + (own ? "outgoing" : "incoming"));
    const bubble = el("div", "", "msg-bubble");
    const header = el("div", "", "msg-header");
    header.append(el("strong", member(message.sender), "msg-author"), el("time", date.format(new Date(message.created)), "msg-time"));
    bubble.append(header);
    if (message.severity) bubble.append(el("strong", severities[message.severity] + " · " + message.location, "incident-label"));
    bubble.append(el("p", message.body, "msg-text"));
    row.append(bubble);
    return row;
  });
  feed.replaceChildren(...(children.length ? children : [el("p", "В этом диалоге пока нет сообщений.", "empty")]));
  if (atBottom) feed.scrollTop = feed.scrollHeight;
}

function taskCard(task) {
  const card = el("article", "", "task-card state-" + task.state);
  const title = el("div", "", "task-header");
  title.append(el("h3", "Поезд " + task.train + " · " + task.sector, "task-title"), el("span", stages[task.state], "badge badge-" + task.state));
  const history = el("ol", "", "audit-trail");
  for (const event of task.events) {
    history.append(el("li", date.format(new Date(event.created)) + " · " + member(event.actor) + " · " + (event.state === "pending" ? "Передана" : stages[event.state]), "audit-entry"));
  }
  card.append(title, el("p", task.event_at.replace("T", " ") + " (МСК) · " + member(task.sender) + " → " + member(task.recipient), "task-meta"));
  if (task.priority === "high") card.append(el("p", "Высокий приоритет", "incident-label"));
  card.append(el("p", task.description), el("p", "Ближайшее действие: " + task.next_action, "task-action-box"), history);
  if (task.recipient === user.user && task.state !== "done") {
    const accepting = task.state === "pending";
    const button = el("button", accepting ? "Подтвердить приём" : "Отметить выполнение", "btn-action-primary");
    button.type = "button";
    button.addEventListener("click", () => action(button, async () => {
      await api("tasks/" + task.id + (accepting ? "/accept" : "/complete"), {});
      await refresh(true);
    }));
    card.append(button);
  }
  return card;
}

function renderTasks() {
  const query = byId("task-search").value.trim().toLocaleLowerCase("ru");
  const filter = byId("task-filter").value;
  const visible = tasks.filter(task =>
    (filter === "all" || task.state === filter) &&
    [task.train, task.sector, task.description, task.next_action].some(value => value.toLocaleLowerCase("ru").includes(query)));
  byId("tasksListContainer").replaceChildren(...(visible.length ? visible.map(taskCard) : [el("p", "По этим условиям задач нет.", "empty")]));
}

async function refresh(force = false) {
  if (!user || (reading && !force)) return;
  const current = ++revision;
  reading = true;
  try {
    if (tab === "qa") return;
    const requestedTab = tab;
    const endpoint = tab === "chat" ? "desk/chat?" + new URLSearchParams({room, peer}) : "tasks";
    const data = await api(endpoint);
    if (current !== revision || requestedTab !== tab) return;
    const version = JSON.stringify(data);
    if (rendered === version) return;
    rendered = version;
    if (requestedTab === "chat") renderChat(data.messages);
    else {
      tasks = data.tasks;
      renderTasks();
    }
  } catch (error) {
    if (current === revision) await handleError(error);
  } finally {
    if (current === revision) reading = false;
  }
}

function exportRows(items) {
  const rows = ["Шифр-связь · Р135", "Ведомость передачи смены", "Сформировано: " + date.format(new Date()) + " (МСК)", "Пользователь: " + member(user.user), ""];
  if (!items.length) rows.push("Зафиксированных задач нет.");
  for (const task of items) {
    rows.push("Поезд " + task.train + ", участок " + task.sector + " · " + stages[task.state],
      task.event_at.replace("T", " ") + " (МСК) · " + member(task.sender) + " → " + member(task.recipient),
      task.description, "Ближайшее действие: " + task.next_action);
    for (const event of task.events) rows.push("  " + date.format(new Date(event.created)) + " · " + member(event.actor) + " · " + (event.state === "pending" ? "Передана" : stages[event.state]));
    rows.push("");
  }
  return rows.join("\n");
}

for (const button of document.querySelectorAll("[data-tab], [data-jump]")) button.addEventListener("click", () => selectTab(button.dataset.tab || button.dataset.jump));
for (const button of document.querySelectorAll("[data-room]")) button.addEventListener("click", () => selectChat(button.dataset.room));
for (const button of document.querySelectorAll("[data-menu]")) button.addEventListener("click", () => drawer(true));
byId("open-menu").addEventListener("click", () => drawer(true));
for (const id of ["close-menu", "sidebar-backdrop"]) byId(id).addEventListener("click", () => drawer(false));
for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", () => byId(button.dataset.close).close());
byId("sidebarSearch").addEventListener("input", event => {
  const query = event.target.value.toLocaleLowerCase("ru");
  for (const item of document.querySelectorAll("[data-room], [data-peer]")) item.hidden = !item.textContent.toLocaleLowerCase("ru").includes(query);
});
byId("task-search").addEventListener("input", renderTasks);
byId("task-filter").addEventListener("change", renderTasks);

byId("login").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  action(event.submitter, async () => {
    await api("login", Object.fromEntries(new FormData(form)));
    form.reset();
    replaceSession(await api("me"));
    await selectChat("general");
  });
});
byId("logout").addEventListener("click", event => action(event.currentTarget, async () => {
  await api("logout", {});
  replaceSession(undefined);
}));
byId("chat-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  action(event.submitter, async () => {
    await api("desk/chat", {room, peer, body: form.elements.body.value});
    form.reset();
    await refresh(true);
  });
});
taskForm.addEventListener("submit", event => {
  event.preventDefault();
  action(event.submitter, async () => {
    await api("tasks", Object.fromEntries(new FormData(taskForm)));
    taskForm.reset();
    setTimeIfEmpty();
    byId("task-filter").value = "all";
    byId("task-search").value = "";
    await refresh(true);
    inform("Задача передана.");
  });
});
byId("new-incident").addEventListener("click", () => {
  byId("incident-error").hidden = true;
  byId("incident-dialog").showModal();
});
byId("incident-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  action(event.submitter, async () => {
    const errorNode = byId("incident-error");
    errorNode.hidden = true;
    try {
      await api("desk/incident", Object.fromEntries(new FormData(form)));
    } catch (error) {
      if (error.status === 401 || error.code === "session_changed") throw error;
      errorNode.textContent = error.message;
      errorNode.hidden = false;
      return;
    }
    form.reset();
    byId("incident-dialog").close();
    await selectChat("incidents");
    inform("Инцидент добавлен в канал.");
  });
});
for (const id of ["show-export", "shift-export"]) byId(id).addEventListener("click", event => action(event.currentTarget, async () => {
  const {tasks: recent} = await api("tasks");
  byId("export-text").textContent = exportRows(recent);
  byId("export-dialog").showModal();
}));
byId("print").addEventListener("click", () => window.print());
byId("download").addEventListener("click", () => {
  const url = URL.createObjectURL(new Blob([byId("export-text").textContent], {type: "text/plain;charset=utf-8"}));
  const link = el("a");
  link.href = url;
  link.download = "Р135-ведомость-передачи-смены.txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

function setClock() {
  byId("liveClock").textContent = clock.format(new Date());
}

byId("open-menu").hidden = true;
setClock();
setInterval(setClock, 1000);
setInterval(() => { if (!document.hidden && !busy) refresh(); }, 2300);
api("me").then(profile => {
  replaceSession(profile);
  return selectChat("general");
}).catch(error => {
  if (error.status !== 401) inform(error.message);
});
