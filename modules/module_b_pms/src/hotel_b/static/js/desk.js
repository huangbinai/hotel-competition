"use strict";

window.desk = (() => {
  const drawer = document.getElementById("desk");
  const ordersPath = "/api/staff/orders";
  const rates = {king: 398, twin: 428, family: 578, suite: 898};
  const money = cents => (cents / 100).toFixed(2);

  function element(tag, text, style) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (style) node.className = style;
    return node;
  }

  function button(text, handler, style = "light") {
    const node = element("button", text, style);
    node.type = "button";
    node.onclick = handler;
    return node;
  }

  function close() {
    drawer.close();
    drawer.replaceChildren();
  }

  drawer.oncancel = event => {
    event.preventDefault();
    if (!drawer.querySelector("[aria-busy=true]")) close();
  };
  window.addEventListener("pagehide", close);

  function frame(title) {
    const form = element("form");
    form.autocomplete = "off";
    form.method = "dialog";
    form.spellcheck = false;
    const head = element("div", null, "desk-head");
    const heading = element("h2", title);
    heading.id = "desk-title";
    drawer.setAttribute("aria-labelledby", heading.id);
    const exit = button("×", close, "desk-exit");
    exit.setAttribute("aria-label", t.desk.close);
    head.append(heading, exit);
    const body = element("div", null, "desk-body");
    const bottom = element("div", null, "desk-bottom");
    form.append(head, body, bottom);
    drawer.replaceChildren(form);
    return {form, body, bottom, heading};
  }

  function nextDay(day) {
    const date = new Date(day);
    date.setUTCDate(date.getUTCDate() + 1);
    return date.toISOString().slice(0, 10);
  }

  function newOrder() {
    const start = data.occupancy.date;
    return {
      check_in_date: start, check_out_date: nextDay(start), room_type: "king",
      check_in_time: "14:00", check_out_time: "12:00",
      nightly_rate_cents: rates.king * 100, guest_count: 1, is_vip: false,
      document_type: "id_card", channel: "frontdesk", payment_method: "unset", payment_status: "unpaid"
    };
  }

  function render(order, editing) {
    const d = t.desk;
    const o = order || newOrder();
    const inHouse = o.status === "I";
    const assigned = Boolean(o.room_no);
    const {form, body, bottom} = frame(!order ? d.create : editing ? d.edit : d.details);
    const info = element("div", null, "desk-info");
    if (order) {
      info.append(element("strong", o.order_id), element("span", o.status_label, "badge " + o.status));
    }
    const stamp = order ? o.booked_at.slice(0, 19).replace("T", " ") :
      data.occupancy.date + " " + new Date().toLocaleTimeString("zh-CN", {timeZone: "Asia/Shanghai", hour12: false}) +
      " · " + d.autoTime;
    info.append(element("span", d.bookedAt + "  " + stamp));
    body.append(info);
    if (editing && inHouse) body.append(element("p", d.checkedIn, "desk-hint"));

    const fields = {};
    function group(title) {
      const panel = element("section");
      panel.append(element("h3", title));
      body.append(panel);
      return panel;
    }

    function field(panel, key, options = {}) {
      const {type = "text", choices, value = o[key], ...attrs} = options;
      const label = element(editing ? "label" : "div", null, key === "notes" ? "wide" : "");
      label.append(element("span", d.fields[key]));
      panel.append(label);
      if (!editing) {
        const text = type === "checkbox" ? (value ? d.vip : d.ordinary) : choices ? choices[value] : value;
        label.append(element("strong", text || "—"));
        return;
      }
      const input = element(choices ? "select" : key === "notes" ? "textarea" : "input");
      if (choices) {
        for (const [code, name] of Object.entries(choices)) input.add(new Option(name, code));
      } else if (key !== "notes") input.type = type;
      Object.assign(input, {name: key, required: type !== "checkbox" && key !== "notes"}, attrs);
      if (type === "checkbox") input.checked = value;
      else input.value = value ?? "";
      label.append(input);
      fields[key] = input;
    }

    const guest = group(d.guestInfo);
    field(guest, "full_name", {maxLength: 80, pattern: ".*\\S.*"});
    field(guest, "phone", {type: "tel", pattern: "1[0-9]{10}|[+][1-9][0-9]{6,14}", title: d.invalid_phone});
    field(guest, "document_type", {choices: d.document_type});
    field(guest, "document_no", {maxLength: 32, title: d.invalid_document});
    field(guest, "guest_count", {type: "number", min: 1, max: 10});
    field(guest, "is_vip", {type: "checkbox", disabled: inHouse});

    const stay = group(d.stayInfo);
    if (editing && !inHouse) body.insertBefore(stay, guest);
    field(stay, "check_in_date", {type: "date", min: inHouse ? o.check_in_date : data.occupancy.date,
      max: "9999-12-30", disabled: inHouse});
    field(stay, "check_out_date", {type: "date", max: "9999-12-31", disabled: inHouse});
    field(stay, "check_in_time", {type: "time", disabled: inHouse});
    field(stay, "check_out_time", {type: "time", disabled: inHouse});
    field(stay, "room_type", {choices: {king: t.king, twin: t.twin, family: t.family, suite: t.suite},
      disabled: inHouse || assigned});
    const availability = element("div", null, "desk-availability wide");
    if (!editing || assigned) {
      const room = element("div");
      room.append(element("span", d.fields.room_no), element("strong", o.room_no || (o.status === "R" ? d.unassigned : "—")));
      stay.append(room);
    }
    if (editing && !inHouse) {
      stay.append(element("p", assigned ? d.assignedHint : d.assignLater, assigned ? "desk-hint wide" : "desk-hint"));
      availability.setAttribute("aria-live", "polite");
      stay.append(availability);
    }

    const billing = group(d.billing);
    field(billing, "channel", {choices: d.channel, disabled: inHouse});
    field(billing, "nightly_rate", {type: "number", min: 0, max: 999999.99, step: 0.01,
      value: money(o.nightly_rate_cents), disabled: inHouse});
    field(billing, "payment_method", {choices: d.payment_method});
    field(billing, "payment_status", {choices: d.payment_status});
    field(billing, "notes", {maxLength: 500, rows: 2});

    const feedback = element("p", null, "desk-error");
    feedback.setAttribute("role", "alert");
    const actions = element("div", null, "desk-actions");
    const total = element("div", null, "desk-total");
    total.setAttribute("aria-live", "polite");
    actions.append(total, order && editing ? button(d.cancelEdit, () => render(order, false)) : button(d.close, close));
    bottom.append(feedback, actions);
    function price(nights, cents) {
      total.replaceChildren(element("span", nights + " " + d.nights + " · " + d.total),
        element("strong", "¥" + money(cents)));
    }
    if (!editing) {
      price(o.nights, o.total_cents);
      if (o.status === "R" || inHouse) actions.append(button(d.edit, () => render(order, true), "primary"));
      return;
    }

    const submit = element("button", order ? d.save : d.confirm, "primary");
    submit.type = "submit";
    actions.append(submit);
    const {check_in_date: start, check_out_date: end, room_type: kind, nightly_rate: rate} = fields;
    const period = [start, end, fields.check_in_time, fields.check_out_time];
    const dates = () => Object.fromEntries(period.map(input => [input.name, input.value]));
    const rateCents = () => Math.round(rate.valueAsNumber * 100);
    function calculate() {
      const nights = (end.valueAsNumber - start.valueAsNumber) / 86400000;
      if (nights > 0 && rate.validity.valid) price(nights, rateCents() * nights);
      else total.textContent = "—";
    }

    let stock = [], revision = 0;
    function showAvailability() {
      if (!stock.length) return;
      const selected = stock.find(row => row.room_type === kind.value);
      submit.disabled = !selected?.available;
      availability.replaceChildren(...stock.map(row => {
        const chip = element("span", row.room_type_label, row === selected ? "chosen" : "");
        chip.append(element("b", row.available ? row.available + " " + t.roomUnit : d.soldOut));
        return chip;
      }));
      if (submit.disabled) availability.append(element("p", d.room_type_full, "wide desk-error"));
    }

    async function refreshRooms() {
      if (start.value && start.validity.valid) {
        end.min = nextDay(start.value);
        if (end.value && end.value < end.min) end.value = end.min;
      }
      calculate();
      if (inHouse) return;
      const current = ++revision;
      stock = [];
      submit.disabled = true;
      if (!period.every(input => input.validity.valid)) {
        availability.replaceChildren(element("p", d.invalid_dates, "wide desk-error"));
        return;
      }
      availability.replaceChildren(element("span", d.checking, "wide"));
      const params = new URLSearchParams(dates());
      if (order) params.set("exclude_id", o.order_id);
      try {
        const rows = await staffRequest("/api/staff/availability?" + params);
        if (!form.isConnected || current !== revision) return;
        stock = rows;
        showAvailability();
      } catch (err) {
        if (!form.isConnected || current !== revision) return;
        availability.replaceChildren(element("p", err.message, "wide desk-error"),
          button(d.retry, refreshRooms, "link wide"));
      }
    }

    for (const input of period) input.oninput = refreshRooms;
    kind.onchange = () => {
      rate.value = rates[kind.value].toFixed(2);
      calculate();
      showAvailability();
    };
    rate.oninput = calculate;
    fields.document_type.onchange = () => {
      fields.document_no.pattern = fields.document_type.value === "id_card" ?
        "[0-9]{17}[0-9Xx]" : "[a-zA-Z0-9][a-zA-Z0-9\\-]{3,31}";
    };
    fields.document_type.onchange();
    refreshRooms();

    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const payload = {
        full_name: fields.full_name.value.trim(), phone: fields.phone.value.trim(),
        document_type: fields.document_type.value, document_no: fields.document_no.value.trim(),
        is_vip: fields.is_vip.checked, guest_count: fields.guest_count.valueAsNumber,
        room_type: kind.value, ...dates(),
        channel: fields.channel.value, nightly_rate_cents: rateCents(),
        payment_method: fields.payment_method.value, payment_status: fields.payment_status.value,
        notes: fields.notes.value
      };
      form.setAttribute("aria-busy", "true");
      form.inert = submit.disabled = true;
      submit.textContent = d.saving;
      feedback.textContent = "";
      try {
        const result = order ? await staffRequest(ordersPath + "/" + o.order_id, "PUT", payload)
          : await staffRequest(ordersPath, "POST", payload);
        if (!form.isConnected) return;
        close();
        await orderSaved(result.order_id);
      } catch (err) {
        if (!form.isConnected) return;
        form.removeAttribute("aria-busy");
        form.inert = submit.disabled = false;
        submit.textContent = order ? d.save : d.confirm;
        feedback.textContent = err.message;
        refreshRooms();
      }
    };
  }

  async function open(orderId) {
    if (drawer.open) return;
    if (!orderId) {
      render(null, true);
      drawer.showModal();
      return;
    }
    const {body} = frame(t.desk.details);
    body.textContent = t.desk.loading;
    drawer.showModal();
    try {
      const order = await staffRequest(ordersPath + "/" + encodeURIComponent(orderId));
      if (body.isConnected) render(order, false);
    } catch (err) {
      if (body.isConnected) body.textContent = err.message;
    }
  }

  async function assign(orderId, checkIn = false) {
    if (drawer.open) return;
    const d = t.desk;
    const url = ordersPath + "/" + encodeURIComponent(orderId);
    const {form, body, bottom, heading} = frame(checkIn ? d.selectAndCheckIn : d.assign);
    const feedback = element("p", null, "desk-error");
    feedback.setAttribute("role", "alert");
    const actions = element("div", null, "desk-actions");
    const confirmText = checkIn ? d.confirmCheckIn : d.confirmRoom;
    const submit = element("button", confirmText, "primary");
    submit.type = "submit";
    const reload = button(d.reload, () => load(), "link");
    actions.append(reload, button(d.close, close), submit);
    bottom.append(feedback, actions);
    drawer.showModal();

    async function load(message = "") {
      body.replaceChildren(element("p", d.checking, "desk-hint"));
      feedback.textContent = message;
      submit.disabled = reload.disabled = true;
      try {
        const order = await staffRequest(url + (checkIn ? "/rooms?mode=check_in" : "/rooms"));
        if (!form.isConnected) return;
        if (!checkIn) heading.textContent = order.room_no ? d.reassign : d.assign;
        const info = element("div", null, "desk-info");
        info.append(element("strong", order.order_id), element("span", order.room_type_label));
        if (order.room_no) info.append(element("span", d.currentRoom + " " + order.room_no));
        if (checkIn && order.room_no) {
          body.replaceChildren(info);
          feedback.textContent = d.reopenCheckIn;
          return;
        }
        const span = order.check_in_date + " " + order.check_in_time + "  –  " +
          order.check_out_date + " " + order.check_out_time;
        const hint = checkIn ? d.chooseAndCheckIn : d.chooseRoom;
        body.replaceChildren(info, element("p", span, "desk-period"),
          element("p", order.rooms.length ? hint : d.noRoom, "desk-hint"));
        const rooms = element("fieldset", null, "desk-choices");
        rooms.append(element("legend", d.freeRooms + " · " + order.rooms.length + " " + t.roomUnit));
        for (const number of order.rooms) {
          const label = element("label");
          const input = element("input");
          Object.assign(input, {type:"radio", name:"room_no", value:number, required:true});
          label.append(input, element("span", number));
          rooms.append(label);
        }
        rooms.onchange = () => {
          submit.disabled = false;
          feedback.textContent = "";
        };
        body.append(rooms);
        form.onsubmit = async event => {
          event.preventDefault();
          if (submit.disabled) return;
          const room = form.elements.room_no.value;
          form.setAttribute("aria-busy", "true");
          form.inert = submit.disabled = true;
          submit.textContent = d.saving;
          try {
            if (checkIn) {
              await staffRequest("/api/sandbox/events", "POST",
                {type:"check_in", order_id:orderId, room_no:room, event_id:eventId()});
            } else {
              await staffRequest(url + "/room", "PUT", {room_no:room, previous_room_no:order.room_no});
            }
            if (!form.isConnected) return;
            close();
            if (checkIn) await orderSaved(orderId, t.checkedIn);
            else await roomAssigned(orderId);
          } catch (err) {
            if (!form.isConnected) return;
            form.removeAttribute("aria-busy");
            form.inert = false;
            submit.textContent = confirmText;
            await load(err.message);
          }
        };
      } catch (err) {
        if (form.isConnected) {
          body.replaceChildren();
          feedback.textContent = err.message;
        }
      } finally {
        reload.disabled = false;
      }
    }
    await load();
  }

  return {open, assign, close};
})();
