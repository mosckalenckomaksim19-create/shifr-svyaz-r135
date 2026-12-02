"use strict";

const byId = id => document.getElementById(id);
const names = { pending: "Ждёт приёма", accepted: "Принята в работу", done: "Выполнена" };
const moscowTime = new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Moscow", dateStyle: "short", timeStyle: "short" });
let profile;
let tasks = [];
let messages = [];
let polling;
let reading = false;
let refreshId = 0;
let actionCount = 0;
let fingerprint = "";

function node(tag, value = "", css = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  element.className = css;
  return element;
}

function inform(text) {
  byId("notice").textContent = text;
  byId("notice").hidden = !text;
}

async function api(path, body) {
  const headers = {};
  if (profile && path !== "me" && path !== "login") headers["X-R135-Actor"] = profile.user;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("api/" + path, {
    headers,
    ...(body === undefined ? {} : { method: "POST", body: JSON.stringify(body) })
  });
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error("Сервер стенда временно недоступен.");
  }
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.error), { status: response.status, code: data.code });
  return data;
}

function reset() {
  clearInterval(polling);
  refreshId += 1;
  reading = false;
  profile = undefined;
  tasks = [];
  messages = [];
  fingerprint = "";
  byId("login").hidden = false;
  byId("workspace").hidden = true;
  byId("logout").hidden = true;
  byId("mattermost").hidden = true;
  byId("identity").textContent = "";
  for (const id of ["login", "task-form", "message-form"]) byId(id).reset();
  byId("task-search").value = "";
  byId("status-filter").value = "all";
  for (const id of ["messages", "tasks"]) byId(id).replaceChildren();
}

function label(id) {
  return profile.members[id] ?? "Участник";
}

function renderTasks() {
  const filter = byId("status-filter").value;
  const search = byId("task-search").value.trim().toLocaleLowerCase("ru");
  const visible = tasks.filter(task =>
    (filter === "all" || task.state === filter) &&
    [task.train, task.sector, task.description, task.next_action].some(value => value.toLocaleLowerCase("ru").includes(search))
  );
  const cards = visible.map(task => {
    const card = node("article", "", "task");
    const header = node("div", "", "task-head");
    const status = node("span", names[task.state], "pill");
    status.dataset.state = task.state;
    header.append(node("h3", "Поезд " + task.train + " · " + task.sector), status);
    card.append(header, node("p", task.event_at.replace("T", " ") + " (МСК) · " + label(task.sender) + " → " + label(task.recipient), "muted"));
    if (task.priority === "high") card.append(node("p", "Высокий приоритет", "priority"));
    card.append(node("p", task.description), node("p", "Ближайшее действие: " + task.next_action));
    const journal = node("ol", "", "journal");
    for (const event of task.events) {
      const eventLabel = event.state === "pending" ? "Передана" : names[event.state];
      journal.append(node("li", moscowTime.format(new Date(event.created)) + " · " + label(event.actor) + " · " + eventLabel));
    }
    card.append(journal);
    if (task.recipient === profile.user && task.state !== "done") {
      const accept = task.state === "pending";
      const action = node("button", accept ? "Подтвердить приём" : "Отметить выполнение", "primary");
      action.addEventListener("click", () => submit(action, async () => {
        await api("tasks/" + task.id + (accept ? "/accept" : "/complete"), {});
      }));
      card.append(action);
    }
    return card;
  });
  byId("tasks").replaceChildren(...(cards.length ? cards : [node("p", "Задач с таким статусом пока нет.", "muted")]));
}

function renderMessages() {
  const selected = byId("dialog").value;
  const list = byId("messages");
  const atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 24;
  const visible = messages.filter(message => selected
    ? (message.sender === profile.user && message.recipient === selected) ||
      (message.sender === selected && message.recipient === profile.user)
    : !message.recipient);
  list.replaceChildren(...visible.map(message => {
    const item = node("li");
    item.append(node("div", label(message.sender) + " · " + moscowTime.format(new Date(message.created)), "muted"), node("div", message.body));
    return item;
  }));
  if (atEnd) list.scrollTop = list.scrollHeight;
}

async function refresh(force = false) {
  if (!profile || (reading && !force)) return;
  const current = profile;
  const requestId = ++refreshId;
  reading = true;
  try {
    const [result, chat] = await Promise.all([
      api("tasks"), current.mattermost ? { messages: [] } : api("messages"),
    ]);
    if (requestId !== refreshId) return;
    const version = JSON.stringify([result.tasks, chat.messages]);
    if (version === fingerprint) return;
    fingerprint = version;
    tasks = result.tasks;
    messages = chat.messages;
    renderTasks();
    if (!profile.mattermost) renderMessages();
  } catch (error) {
    if (requestId !== refreshId) return;
    if (await recoverSession(error)) return;
    if (error.status === 401 || error.status === 403) reset();
    inform(error.message || "Связь со стендом потеряна.");
  } finally {
    if (requestId === refreshId) reading = false;
  }
}

async function submit(button, action) {
  if (button.disabled) return;
  actionCount++;
  button.disabled = true;
  inform("");
  try {
    await action();
    await refresh(true);
  } catch (error) {
    if (await recoverSession(error)) return;
    if (error.status === 401 && profile) reset();
    inform(error.message || "Действие не выполнено.");
  } finally {
    actionCount--;
    button.disabled = false;
  }
}

function showProfile(nextProfile) {
  const changed = profile?.user !== nextProfile.user;
  profile = nextProfile;
  byId("identity").textContent = label(profile.user);
  byId("task-sender").textContent = "Отправитель: " + label(profile.user);
  const peers = Object.keys(profile.members).filter(id => id !== profile.user).sort((a, b) => label(a).localeCompare(label(b)));
  const recipient = byId("task-form").elements.recipient;
  const selected = recipient.value;
  recipient.replaceChildren(new Option("Выбрать участника", ""), ...peers.map(id => new Option(label(id), id)));
  if (peers.includes(selected)) recipient.value = selected;
  byId("dialog").replaceChildren(new Option("Общий канал", ""), ...peers.map(id => new Option(label(id), id)));
  byId("login").hidden = true;
  byId("workspace").hidden = false;
  byId("logout").hidden = false;
  byId("mattermost").hidden = !profile.mattermost;
  byId("chat").hidden = profile.mattermost;
  if (changed) {
    refreshId += 1;
    reading = false;
    tasks = [];
    messages = [];
    fingerprint = "";
    renderTasks();
    renderMessages();
  }
}

async function recoverSession(error) {
  if (error.code !== "session_changed") return false;
  const previous = profile;
  try {
    const active = await api("me");
    if (profile !== previous) return true;
    showProfile(active);
    inform("Активная учётная запись: " + label(active.user) + ". Проверьте отправителя и получателя. Введённые данные карточки сохранены в этой вкладке.");
  } catch (sessionError) {
    if (profile !== previous) return true;
    if (sessionError.status === 401 || sessionError.status === 403) reset();
    inform(sessionError.message);
  }
  return true;
}

async function start() {
  showProfile(await api("me"));
  clearInterval(polling);
  await refresh();
  if (profile) polling = setInterval(() => { if (!actionCount && !document.hidden) refresh(); }, 2000);
}

byId("login").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  submit(event.submitter, async () => {
    await api("login", Object.fromEntries(new FormData(form)));
    form.reset();
    await start();
  });
});
byId("logout").addEventListener("click", event => submit(event.currentTarget, async () => {
  await api("logout", {});
  reset();
}));
byId("task-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  submit(event.submitter, async () => {
    await api("tasks", Object.fromEntries(new FormData(form)));
    form.reset();
  });
});
byId("message-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  submit(event.submitter, async () => {
    await api("messages", { body: form.elements.body.value, recipient: byId("dialog").value });
    form.reset();
  });
});
byId("status-filter").addEventListener("change", renderTasks);
byId("task-search").addEventListener("input", renderTasks);
byId("dialog").addEventListener("change", renderMessages);
start().catch(error => { if (error.status !== 401) inform(error.message); });
