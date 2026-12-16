"use strict";

const $ = id => document.getElementById(id);
const icons = {
  sliders: "M4 6h4m4 0h8M4 18h9m4 0h3M8 6a2 2 0 1 0 4 0 2 2 0 0 0-4 0Zm5 12a2 2 0 1 0 4 0 2 2 0 0 0-4 0Z",
  reset: "M3 11a9 9 0 1 1 2 7M3 4v7h7",
  date: "M7 3v4m10-4v4M3 10h18M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z",
  plus: "M5 12h14M12 5v14",
  bolt: "M13 2 4 14h7l-1 8 10-13h-8Z",
  book: "M5 3h14v18H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 17h16M8 8h6m-6 4h4",
  send: "M21 3 3 10l8 3 3 8 7-18ZM11 13 21 3",
  box: "m3 7 9-5 9 5v10l-9 5-9-5ZM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5",
  room: "M3 21h18M6 21V3h12v18m-4-9h.5",
  rate: "M4 19 20 5M9 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Zm11 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Z",
  out: "M11 4H4v16h7m-2-8h12m-5-5 5 5-5 5",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
  star: "M12 3l3 6 6 1-4.5 4.5 1 6-5.5-3-5.5 3 1-6L3 10l6-1Z",
  edit: "m4 16 12-12 4 4L8 20H4Zm10-10 4 4",
  inbox: "M3 13 7 5h10l4 8v6H3ZM3 13h6l1 3h4l1-3h6",
};

let t, data, selected, noticeTimer;
let changing = false;
let version = 0;

function icon(key) {
  return `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[key]}"/></svg>`;
}

function badge(key, label) {
  return `<span class="badge ${key}">${label}</span>`;
}

function table(headings, rows) {
  return `<table><thead><tr>${headings.map(h => `<th>${h}</th>`).join("")}</tr></thead>
    <tbody>${rows.join("")}</tbody></table>`;
}

function short(day) {
  return day ? day.slice(5, 10).replace("-", "/") : "—";
}

function orderBadge(o) {
  return badge(o.status, o.status_label);
}

function numberLabel(o) {
  return o.room_no || (o.status === "R" ? t.desk.unassigned : "—");
}

function guest(o) {
  const name = o.guest_name.replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  return name + (o.is_vip ? '<span class="vip">VIP</span>' : "");
}

function drawSummary() {
  const s = data.occupancy;
  $("date").innerHTML = `${icon("date")}${t.date} ${s.date.replaceAll("-", ".")}`;
  const stats = [
    ["room", t.total, s.total, t.roomUnit],
    ["rate", t.rate, s.occupancy_rate, "%"],
    ["out", t.departures, s.checked_out, t.roomUnit],
    ["clock", t.pendingCount, data.tasks.filter(x => x.status === "pending").length, t.taskUnit],
  ];
  $("summary").innerHTML = stats.map(([key, title, value, unit]) =>
    `<div><span>${icon(key)}${title}</span><b>${value}</b><small>${unit}</small></div>`).join("");
}

const collator = new Intl.Collator("zh-CN-u-co-pinyin", {numeric:true, sensitivity:"base"});
const orderSort = {key:"booked_at", direction:-1};
const statusOrder = ["R", "I", "O", "C"];
const columns = [
  ["room_no", "room"], ["room_type_label", "roomType"], ["order_id", "order"], ["guest_name", "guest"],
  ["booked_at", "booked"], ["check_in_date", "checkInDate"],
  ["check_out_date", "checkOutDate"], ["status", "state"]
];

function compareOrders(a, b) {
  const {key, direction} = orderSort;
  let result;
  if (key === "status") {
    result = statusOrder.indexOf(a.status) - statusOrder.indexOf(b.status);
  } else if (key === "booked_at") {
    result = Date.parse(a[key]) - Date.parse(b[key]);
  } else if (key === "check_in_date" || key === "check_out_date") {
    const time = key.replace("_date", "_time");
    result = collator.compare(a[key] + "T" + a[time], b[key] + "T" + b[time]);
  } else if (key === "room_no" && (!a.room_no || !b.room_no)) {
    result = Number(!a.room_no) - Number(!b.room_no);
  } else {
    result = collator.compare(a[key], b[key]);
  }
  return direction * (result || collator.compare(a.order_id, b.order_id));
}

function orderTable(orders, chosen) {
  const headings = columns.map(([key, label]) => {
    const active = orderSort.key === key;
    const up = orderSort.direction > 0;
    const sort = active ? (up ? "ascending" : "descending") : "none";
    return `<th scope="col" aria-sort="${sort}"><button data-sort="${key}">${t[label]}
      <span aria-hidden="true">${active ? (up ? "↑" : "↓") : "↕"}</span></button></th>`;
  }).join("");
  const rows = orders.map(o => `<tr data-order="${o.order_id}" class="${o === chosen ? "selected" : ""}">
    <td><button class="pick" aria-pressed="${o === chosen}">${numberLabel(o)}</button></td>
    <td>${o.room_type_label}</td>
    <td>${o.order_id}</td><td>${guest(o)}</td>
    <td title="${o.booked_at}">${short(o.booked_at)} <small>${o.booked_at.slice(11,16)}</small></td>
    <td title="${o.check_in_date}">${short(o.check_in_date)} <small>${o.check_in_time}</small></td>
    <td title="${o.check_out_date}">${short(o.check_out_date)} <small>${o.check_out_time}</small></td>
    <td>${orderBadge(o)}</td>
    <td><button class="link detail" aria-label="${t.details} ${o.order_id}">${t.details}</button></td></tr>`);
  return `<table><thead><tr>${headings}<th scope="col">${t.operation}</th></tr></thead>
    <tbody>${rows.join("")}</tbody></table>${orders.length ? "" : `<p class="empty">${t.noOrders}</p>`}`;
}

function drawOrders() {
  const q = $("search").value.trim().toUpperCase();
  const filter = $("filter").value;
  const orders = data.orders.filter(o => (!filter || o.status === filter)
    && (o.order_id.includes(q) || numberLabel(o).includes(q) || o.room_type_label.includes(q)
      || o.guest_name.toUpperCase().includes(q)));
  orders.sort(compareOrders);
  const chosen = orders.find(o => o.order_id === selected) || orders[0];
  selected = chosen?.order_id;
  $("orderCount").textContent = `${orders.length} / ${data.orders.length}`;
  $("orders").innerHTML = orderTable(orders, chosen);
  if (!chosen) {
    $("selection").innerHTML = `<p class="empty">${t.pickOrder}</p>`;
    $("actions").replaceChildren();
    $("feedback").textContent = "";
    return;
  }
  const o = chosen;
  $("selection").innerHTML = `<div class="room">
    <div><strong>${numberLabel(o)}</strong> ${o.room_type_label}</div>${orderBadge(o)}</div>
    <div class="guest"><span>${guest(o)}</span><span>${o.order_id}</span>
    <span>${short(o.check_in_date)} ${o.check_in_time} – ${short(o.check_out_date)} ${o.check_out_time}</span></div>`;
  const buttons = [];
  const button = (type, label, glyph, style, disabled = false) => buttons.push(
    `<button data-action="${type}" class="${style}" ${disabled ? "disabled" : ""}>${icon(glyph)}${label}</button>`);
  let hint = "endedHint";
  if (o.status === "R") {
    const future = o.check_in_date > data.occupancy.date;
    const expired = Date.now() >= Date.parse(o.check_out_date + "T" + o.check_out_time + "+08:00");
    hint = expired ? "pastHint" : future ? "futureHint" : o.room_no ? "assignedHint" : "assignHint";
    if (o.room_no) {
      button("check_in", t.check_in, "room", future ? "light wide" : "primary wide", future || expired);
      button("assign", t.desk.reassign, "edit", future ? "primary" : "light", expired);
      button("unassign", t.unassign, "reset", "light");
      button("cancel", t.cancel, "out", "link wide");
    } else {
      button("assign", t.desk.assign, "room", "primary wide", expired);
      button("check_in", t.check_in, "book", "light", future || expired);
      button("cancel", t.cancel, "out", "light");
    }
  } else if (o.status === "I") {
    hint = "stayHint";
    button("extend", t.extend, "plus", "primary wide");
    button("check_out", t.check_out, "out", "light wide");
  }
  $("actions").innerHTML = buttons.join("");
  $("feedback").textContent = t[hint];
}

function drawTasks() {
  const events = {vip_welcome: t.vip, guide_check_in: t.registration, prepare_room: t.checkoutEvent};
  const time = value => value ? value.slice(11, 19) : "—";
  $("records").innerHTML = !data.tasks.length ?
    `<div class="empty record">${icon("inbox")}<div><b>${t.noTasks}</b><p>${t.noTasksHint}</p></div></div>` :
    table([t.created, t.source, t.kind, t.target, t.receipt, t.ackTime], data.tasks.map(x =>
      `<tr><td>${time(x.created_at)}</td><td>${events[x.kind]}</td>
       <td>${x.kind_label} ${x.room_no || ""}</td><td>${x.target_label}</td>
       <td>${badge(x.status, x.status_label)}</td><td data-label="${t.ackTime}">${time(x.received_at)}</td></tr>`));
}

function drawForecast() {
  const {days, items} = data.forecast;
  $("supplyCount").textContent = t.supplyCount.replace("{count}", items.length);
  $("workload").innerHTML = days.map(d => `<div>
    <b>${short(d.date)} ${d.weekday} <em>${d.day_label} ×${d.holiday_factor}</em></b>
    ${d.calendar_known ? "" : `<small>${t.calendarPending}</small>`}
    <span>${t.arrivals} ${d.arrivals} · ${t.out} ${d.departures}</span>
    <span>${t.turnovers} ${d.turnovers} · ${t.stays} ${d.stayovers}</span></div>`).join("");
  $("forecast").innerHTML = table(
    [t.item, ...days.map(d => short(d.date)), t.stock, t.safety, t.suggested, t.level, t.shortage],
    items.map(i => `<tr><td><b>${i.item_label}</b> <small>/${i.unit}</small></td>
      ${i.demand.map((q, j) => `<td data-label="${short(days[j].date)}">${q}</td>`).join("")}
      <td data-label="${t.stock}"><button data-item="${i.item}" aria-label="${t.edit} ${i.item_label}">${i.stock}${icon("edit")}</button></td>
      <td data-label="${t.safety}">${i.safety}</td><td class="suggest" data-label="${t.suggested}">${i.suggested || "—"}</td>
      <td>${badge(i.level, i.level_label)}</td><td data-label="${t.shortage}">${short(i.shortage_date)}</td></tr>`));
  const shopping = items.filter(i => i.suggested).map(i =>
    `<span>${i.item_label} <b>${i.suggested}</b> ${i.unit}</span>`);
  $("shopping").innerHTML = `<b>${t.list}</b>${shopping.join("") || t.enough}`;
  $("math").innerHTML = `<p>${t.supplyQuotas}</p><p>${t.rule}</p>` + items.map(i =>
    `<span>${i.item_label} · ${t.tomorrow} ⌈${i.base[0]} × ${i.factor.toFixed(2)} × ${days[0].holiday_factor}⌉ = ${i.demand[0]}</span>`
  ).join("") + `<p>${t.warning}</p>`;
}

function notify(message) {
  clearTimeout(noticeTimer);
  $("notice").textContent = message;
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 3000);
}

async function request(url) {
  const response = await fetch(url, {cache:"no-store"});
  const result = await response.json();
  if (!response.ok) throw new Error(t?.[result.detail] || t?.invalid_request || response.statusText);
  return result;
}

async function refresh(force = false) {
  const current = ++version;
  try {
    const next = await request("/api/sandbox");
    if (version !== current) return;
    const changed = (key) => force || JSON.stringify(data?.[key]) !== JSON.stringify(next[key]);
    const orders = changed("orders") || changed("occupancy");
    const tasks = changed("tasks"), forecast = changed("forecast");
    data = next;
    $("system").textContent = t.online;
    $("system").classList.remove("offline");
    if (orders || tasks) drawSummary();
    if (orders) drawOrders();
    if (tasks) drawTasks();
    if (forecast) drawForecast();
    if (!$("guide").hidden) {
      $("guide").hidden = true;
      $("top").hidden = false;
      $("lobby").hidden = location.hash === "#rooms";
    }
  } catch {
    if (version !== current) return;
    $("system").textContent = t.offline;
    $("system").classList.add("offline");
    if (!$("guide").hidden) $("loadError").hidden = false;
    else if (force) notify(t.unavailable);
  }
}

async function update(path, payload, message) {
  if (changing) return;
  changing = true;
  ++version;
  $("save").disabled = true;
  try {
    const result = await staffRequest("/api/sandbox/" + path, "POST", payload);
    if ($("dialog").open) $("dialog").close();
    if (path === "reset") {
      selected = null;
      $("search").value = $("filter").value = "";
    }
    if (path === "events" && !result.duplicate) $("filter").value = "";
    await refresh(true);
    if (path === "events" || path === "reset") revealSelected();
    notify(result.duplicate ? t.duplicate : message || t.updated);
  } catch (err) {
    const text = err.message;
    if ($("dialog").open) $("error").textContent = text;
    else notify(text);
  } finally {
    changing = false;
    $("save").disabled = false;
  }
}

async function performAction(type, order) {
  if (changing) return;
  const {order_id, room_no} = order;
  if (type === "assign") return desk.assign(order_id);
  const payload = {type, event_id: eventId(), order_id};
  if (type === "check_in" && room_no) {
    return update("events", {...payload, previous_room_no:room_no}, t.checkedIn);
  }
  if (type === "cancel") {
    return openDialog(t.cancel, `<p>${order_id} · ${t.cancelPrompt}</p>`, t.cancel,
      () => update("events", payload, t.bookingCancelled));
  }
  if (type !== "check_in" && type !== "unassign") {
    return update("events", payload, type === "check_out" ? t.sent : t.updated);
  }
  changing = true;
  try {
    if (type === "unassign") {
      await staffRequest("/api/staff/orders/" + order_id + "/room", "PUT",
        {room_no:null, previous_room_no:room_no});
      await orderSaved(order_id, t.unassigned);
    } else {
      await staffRequest("/api/sandbox/events", "POST", {...payload, type:"start_check_in"});
      if (staffActive) await desk.assign(order_id, true);
      await refresh(true);
    }
  } catch (err) {
    notify(err.message);
  } finally {
    changing = false;
  }
}

function openDialog(title, fields, submit, action) {
  $("dialogTitle").textContent = title;
  $("fields").innerHTML = fields;
  $("error").textContent = "";
  $("save").textContent = submit;
  $("save").disabled = false;
  $("form").onsubmit = event => { event.preventDefault(); action(); };
  $("dialog").showModal();
}

function editStock(item) {
  const current = data.forecast.items.find(i => i.item === item);
  openDialog(t.edit, `<label>${current.item_label} / ${current.unit}
    <input id="count" type="number" value="${current.stock}" required min="0" max="999999"></label>`,
    t.apply, () => update("stock", {item, stock: $("count").valueAsNumber}));
  $("count").select();
}

let staffActive = false, expiryTimer, afterLogin;

function setSession(info) {
  clearTimeout(expiryTimer);
  staffActive = info.authenticated;
  $("account").textContent = staffActive ? t.logout : t.login;
  if (staffActive) {
    const delay = Math.max(Date.parse(info.expires_at) - Date.now(), 0);
    expiryTimer = setTimeout(() => setSession({authenticated:false}), delay);
  } else {
    activities.close();
    desk.close();
    if ($("dialog").open) $("dialog").close();
  }
}

async function staffRequest(path, method = "GET", body) {
  const options = {method, cache:"no-store", credentials:"same-origin"};
  if (body !== undefined) {
    options.headers = {"Content-Type":"application/json"};
    options.body = JSON.stringify(body);
  }
  let res, value;
  try {
    res = await fetch(path, options);
    value = await res.json();
  } catch {
    throw new Error(t.unavailable);
  }
  if (!res.ok) {
    const code = value.detail;
    if (code === "staff_required") {
      setSession({authenticated:false});
      notify(t.staff_required);
    }
    throw new Error(t[code] || t.desk[code] || t.activities[code] || t.invalid_request);
  }
  return value;
}

function requireLogin(action) {
  if (staffActive) return action();
  afterLogin = action;
  $("loginError").textContent = "";
  $("login").showModal();
}

function bindLogin() {
  $("account").onclick = async () => {
    if (!staffActive) return requireLogin(() => notify(t.signedIn));
    try {
      const result = await staffRequest("/api/staff/logout", "POST", {});
      setSession(result);
      notify(t.signedOut);
    } catch (err) {
      notify(err.message);
    }
  };
  $("dismissLogin").onclick = () => $("login").close();
  $("login").onclose = () => {
    $("loginForm").reset();
    afterLogin = null;
  };
  $("loginForm").onsubmit = async e => {
    e.preventDefault();
    const action = afterLogin;
    $("signIn").disabled = true;
    try {
      const password = $("password").value;
      const state = await staffRequest("/api/staff/login", "POST", {password});
      setSession(state);
      if ($("login").open) {
        $("login").close();
        action();
        activities.poll();
      }
    } catch (err) {
      $("loginError").textContent = err.message;
      $("password").select();
    } finally {
      $("signIn").disabled = false;
    }
  };
}

async function checkSession() {
  try {
    const state = await staffRequest("/api/staff/session");
    $("lan").hidden = !state.lan_url;
    if (state.lan_url) {
      $("lanUrl").href = state.lan_url;
      $("lanUrl").textContent = state.lan_url;
    }
    setSession(state);
    if (staffActive) activities.poll();
  } catch {
    setSession({authenticated:false});
  }
}

function revealSelected() {
  const panel = $("orders");
  const row = panel.querySelector(".selected");
  if (!row) return;
  const top = row.getBoundingClientRect().top - panel.getBoundingClientRect().top;
  const header = panel.querySelector("thead").offsetHeight;
  if (top < header || top + row.offsetHeight > panel.clientHeight) panel.scrollTop += top - header;
}

async function orderSaved(orderId, message = t.orderSaved) {
  selected = orderId;
  $("search").value = $("filter").value = "";
  await refresh(true);
  revealSelected();
  notify(message);
}

function roomAssigned(orderId) {
  return orderSaved(orderId, t.roomAssigned);
}

function selectOrder(event) {
  const sort = event.target.closest("[data-sort]");
  if (sort) {
    const key = sort.dataset.sort;
    orderSort.direction = orderSort.key === key ? -orderSort.direction : 1;
    orderSort.key = key;
    drawOrders();
    $("orders").scrollTop = 0;
    $("orders").querySelector(`[data-sort="${key}"]`).focus({preventScroll:true});
    return;
  }
  const row = event.target.closest("[data-order]");
  if (!row) return;
  const orderId = row.dataset.order;
  const showDetails = event.target.closest("button.detail");
  selected = orderId;
  drawOrders();
  if (showDetails) {
    requireLogin(() => desk.open(orderId));
    return;
  }
  $("orders").querySelector(".selected .pick").focus({preventScroll:true});
  if (innerWidth < 891) $("selection").scrollIntoView({block:"nearest"});
}

async function start() {
  const [common, deskLabels, activityLabels, roomLabels] = await Promise.all(
    ["zh", "desk.zh", "activities.zh", "rooms.zh"].map(name => request(`/static/i18n/${name}.json`)));
  t = {...common, desk:deskLabels, activities:activityLabels, rooms:roomLabels};
  document.title = t.heading + " · " + t.brand;
  document.querySelectorAll("[data-t]").forEach(el => {
    const {icon: glyph, t: key} = el.dataset;
    el.innerHTML = (glyph ? icon(glyph) : "") + t[key];
  });
  $("search").placeholder = t.search;
  $("search").setAttribute("aria-label", t.search);
  $("filter").setAttribute("aria-label", t.state);
  $("filter").innerHTML = ["", ...statusOrder].map(s =>
    `<option value="${s}">${t[s || "all"]}</option>`).join("");
  $("search").oninput = $("filter").onchange = () => {
    if (data) drawOrders();
    $("orders").scrollTop = 0;
  };
  bindLogin();
  activities.bind();
  roomView.bind();
  $("settings").setAttribute("aria-label", t.settings);
  $("settings").title = t.settings;
  $("orders").onclick = selectOrder;
  $("actions").onclick = e => {
    const type = e.target.closest("button")?.dataset.action;
    const order = data.orders.find(o => o.order_id === selected);
    if (type && order) requireLogin(() => performAction(type, order));
  };
  $("calendar").onclick = () => activities.open("settings");
  $("close").onclick = () => $("dialog").close();
  $("reserve").onclick = () => data ? requireLogin(() => desk.open()) : notify(t.unavailable);
  $("reset").onclick = () => requireLogin(() => openDialog(t.reset, `<p>${t.resetPrompt}</p>`, t.confirmReset,
    () => update("reset", {confirm:true})));
  $("forecast").onclick = e => {
    const item = e.target.closest("[data-item]")?.dataset.item;
    if (item) requireLogin(() => editStock(item));
  };
  const links = [...document.querySelectorAll("nav a")];
  function markSection() {
    let active = "lobby";
    for (const key of ["tasks", "supplies"]) {
      if ($(key).getBoundingClientRect().top < 150) active = key;
    }
    if (innerHeight + scrollY >= document.body.scrollHeight - 2) {
      active = location.hash === "#tasks" && $("tasks").getBoundingClientRect().top > 0
        ? "tasks" : "supplies";
    }
    if (location.hash === "#rooms") active = "rooms";
    links.forEach(a => a.classList.toggle("active", a.hash === "#" + active));
  }
  function route() {
    const showRooms = location.hash === "#rooms";
    const leaving = !$("rooms").hidden;
    $("lobby").hidden = showRooms || !$("guide").hidden;
    $("rooms").hidden = !showRooms;
    document.title = (showRooms ? t.roomManagement : t.heading) + " · " + t.brand;
    if (showRooms) {
      window.scrollTo(0, 0);
      roomView.show();
    } else if (leaving) {
      roomView.hide();
      refresh(true);
      (["#tasks", "#supplies"].includes(location.hash)
        ? $(location.hash.slice(1)) : $("lobby")).scrollIntoView();
    }
    markSection();
  }
  window.addEventListener("scroll", markSection, {passive:true});
  window.addEventListener("hashchange", route);
  window.addEventListener("focus", checkSession);
  await Promise.all([checkSession(), refresh(true)]);
  route();
  setInterval(() => { if (staffActive && !document.hidden) checkSession(); }, 15000);
  setInterval(() => { if (!document.hidden && !changing && $("rooms").hidden) refresh(); }, 1800);
  setInterval(() => { if (!document.hidden && !$("rooms").hidden) roomView.refresh(); }, 3000);
}

if (location.protocol === "http:" || location.protocol === "https:") {
  if ($("theme").sheet) start().catch(() => { $("loadError").hidden = false; });
  else $("loadError").hidden = false;
}
