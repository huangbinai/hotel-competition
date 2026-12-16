"use strict";

const roomView = (() => {
  const states = ["available", "occupied", "reserved"];
  const dayLength = 86400000;
  let labels, report, currentRoom, selectedStart = "", calendar = false;
  let active = false, version = 0, loading = false;

  // The API provides hotel wall times without an offset. Use a uniform
  // 24-hour scale so browser timezone and daylight saving cannot shift bars.
  const stamp = value => Date.parse(value.length === 10 ? value + "T00:00Z" : value + "Z");
  const shift = (day, n) => new Date(stamp(day) + n * dayLength).toISOString().slice(0, 10);
  const period = s => s.start.replace("T", " ") + " – " + s.end.replace("T", " ");
  const colors = {I:"occupied", R:"reserved", O:"past"};
  const overdue = s => s.status === "I" && s.end <= report.now;

  function liveRooms() {
    const totals = states.map(key => `<span data-state="${key}">${labels.states[key]}
      <b>${report.rooms.filter(r => r.state === key).length}</b></span>`);
    const floors = new Map();
    for (const room of report.rooms) {
      const floor = Number(room.room_no.slice(0, -2));
      if (!floors.has(floor)) floors.set(floor, []);
      floors.get(floor).push(room);
    }
    const groups = [...floors].map(([floor, rooms]) => `
      <section class="rv-floor">
        <h2>${floor} ${labels.floor}</h2>
        <div class="rv-cards">${rooms.map(r => `
          <button data-no="${r.room_no}" data-state="${r.state}">
            <strong>${r.room_no}</strong><span>${r.room_type_label}</span>
            <b>${r.state_label}</b>
          </button>`).join("")}
        </div>
      </section>`).join("");
    return `<div class="rv-toolbar">
        <h2>${icon("room")}${t.total} ${report.rooms.length} ${t.roomUnit}</h2>
        <div class="rv-key">${totals.join("")}</div>
      </div>${groups}<p class="rv-hint">${labels.hint}</p>`;
  }

  function timeline() {
    const origin = stamp(report.start);
    const position = time => (stamp(time) - origin) / (7 * dayLength) * 100;
    const now = position(report.now);
    const marker = now >= 0 && now < 100 ? `<i style="left:${now}%"></i>` : "";
    const days = Array.from({length:7}, (_, i) => {
      const day = shift(report.start, i);
      return `<span class="${day === report.today ? "rv-today" : ""}">
        ${short(day)} · ${labels.weekdays[new Date(stamp(day)).getUTCDay()]}</span>`;
    });
    function bar(stay) {
      const left = Math.max(0, position(stay.start));
      const right = Math.min(100, overdue(stay) ? now : position(stay.end));
      if (right <= left) return "";
      const hint = [stay.order_id, stay.status_label, period(stay), overdue(stay) ? labels.overdue : ""].join(" ");
      return `<span class="rv-block" title="${hint}" data-state="${colors[stay.status]}"
        style="left:${left}%;width:${right - left}%">${stay.order_id} · ${stay.status_label}</span>`;
    }
    const rows = report.rooms.map(r => `<button class="rv-track" data-no="${r.room_no}">
      <span class="rv-name"><strong>${r.room_no}</strong> ${r.room_type_label}</span>
      <span class="rv-rail">${r.stays.map(bar).join("")}${marker}</span></button>`);
    return `<div class="rv-toolbar">
        <div class="rv-pager">
          <button data-shift="-7" aria-label="${labels.previous}" title="${labels.previous}">‹</button>
          <input id="rv-start" aria-label="${labels.start}" type="date" min="0001-01-01" max="9999-12-24" value="${report.start}">
          <button data-shift="7" aria-label="${labels.next}" title="${labels.next}">›</button>
          <button data-shift="0">${labels.today}</button>
        </div>
        <div class="rv-key">${Object.entries(colors).map(([status, state]) =>
          `<span data-state="${state}">${t[status]}</span>`).join("")}</div>
      </div>
      <div class="scroll" id="rv-week" tabindex="0">
        <div class="rv-track rv-days"><b class="rv-name">${t.room} · ${t.roomType}</b>
          <div>${days.join("")}</div></div>${rows.join("")}
      </div><p class="rv-hint">${labels.weekHint}</p>`;
  }

  function pending() {
    const items = report.unassigned;
    const counts = [...new Set(report.rooms.map(r => r.room_type))].map(type =>
      `<span>${t[type]} <b>${items.filter(s => s.room_type === type).length}</b></span>`);
    const rows = items.map(s => `<tr><td>${s.order_id}</td><td>${s.room_type_label}</td>
      <td>${s.status_label}</td><td>${period(s)}</td></tr>`);
    const dates = report.start + " – " + shift(report.end, -1);
    return `<summary><strong>${labels.pending}</strong> ${labels.total.replace("{count}", items.length)}
        <small>${dates}</small><span class="rv-counts">${counts.join("")}</span>
      </summary>
      <p>${items.length ? labels.pendingHint : labels.pendingEmpty}</p>
      ${items.length ? `<div class="scroll">${table([t.order, t.roomType, t.state, labels.period], rows)}</div>` : ""}`;
  }

  function detail(no) {
    const dialog = $("roomDetail");
    const room = report.rooms.find(r => r.room_no === no);
    if (!room) return dialog.close();
    currentRoom = no;
    $("rv-number").textContent = room.room_no + " · " + room.room_type_label;
    $("rv-details").innerHTML = `<p>${labels.current}
        <b data-state="${room.state}">${room.state_label}</b></p>
      <h3>${labels.stays}</h3>
      ${room.stays.map(stay => `<section>
        <strong>${stay.order_id}</strong>
        <b data-state="${colors[stay.status]}">${stay.status_label}</b>
        <p>${period(stay)}</p>
        ${overdue(stay) ? `<p class="rv-alert">${labels.overdue}</p>` : ""}
      </section>`).join("") || `<p class="empty">${labels.noStays}</p>`}`;
    if (!dialog.open) dialog.showModal();
  }

  function draw() {
    const board = $("rv-board");
    const previous = $("rv-week");
    const top = previous?.scrollTop || 0, left = previous?.scrollLeft || 0;
    const focus = document.activeElement.dataset.no;
    const pendingScroll = $("rv-pending").querySelector(".scroll");
    board.innerHTML = calendar ? timeline() : liveRooms();
    if (calendar) $("rv-week").scrollTo(left, top);
    if (focus) board.querySelector(`[data-no="${focus}"]`)?.focus({preventScroll:true});
    const y = pendingScroll?.scrollTop || 0, x = pendingScroll?.scrollLeft || 0;
    $("rv-pending").innerHTML = pending();
    $("rv-pending").querySelector(".scroll")?.scrollTo(x, y);
    if ($("roomDetail").open) detail(currentRoom);
  }

  async function refresh(force = false) {
    if (!active || (loading && !force)) return;
    const id = ++version;
    loading = true;
    const query = calendar && selectedStart ? "?start=" + selectedStart : "";
    try {
      const next = await request("/api/rooms/calendar" + query);
      if (id !== version) return;
      const changed = force || JSON.stringify(next) !== JSON.stringify(report);
      report = next;
      $("system").textContent = t.online;
      $("system").classList.remove("offline");
      $("rv-message").hidden = true;
      $("rv-time").textContent = labels.clock + " " + report.now.replace("T", " ");
      if (changed) draw();
    } catch {
      if (id !== version) return;
      $("system").textContent = t.offline;
      $("system").classList.add("offline");
      $("rv-message").textContent = labels.offline;
      $("rv-message").hidden = false;
    } finally {
      if (id === version) loading = false;
    }
  }

  function changeDate(value) {
    if (value && (value < "0001-01-01" || value > "9999-12-24")) return;
    selectedStart = value;
    refresh(true);
  }

  function bind() {
    labels = t.rooms;
    $("rooms").innerHTML = `
      <div class="heading">
        <div><h1>${t.roomManagement}</h1><small id="rv-time"></small></div>
        <div class="rv-tabs">
          <button data-view="live" aria-pressed="true">${icon("room")}${labels.live}</button>
          <button data-view="calendar" aria-pressed="false">${icon("date")}${labels.calendar}</button>
        </div>
      </div>
      <p id="rv-message" role="status">${labels.loading}</p>
      <section id="rv-board" class="panel"></section>
      <details id="rv-pending" class="panel"></details>`;
    const dialog = $("roomDetail");
    dialog.setAttribute("aria-labelledby", "rv-number");
    dialog.innerHTML = `<div><h2 id="rv-number"></h2>
      <button aria-label="${t.desk.close}">×</button></div><div id="rv-details"></div>`;
    dialog.querySelector("button").onclick = () => dialog.close();
    $("rooms").onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      const {no, shift:delta, view} = button.dataset;
      if (no) detail(no);
      if (delta) changeDate(delta === "0" ? "" : shift(report.start, Number(delta)));
      if (view) {
        calendar = view === "calendar";
        for (const item of $("rooms").querySelectorAll("[data-view]")) {
          item.setAttribute("aria-pressed", String(item === button));
        }
        refresh(true);
      }
    };
    $("rooms").onchange = event => {
      const input = event.target;
      if (input.id !== "rv-start") return;
      if (input.validity.valid && input.value) changeDate(input.value);
      else input.value = report.start;
    };
  }

  function show() {
    active = true;
    return refresh(true);
  }

  function hide() {
    active = loading = false;
    ++version;
    $("roomDetail").close();
  }

  return {bind, show, hide, refresh};
})();
