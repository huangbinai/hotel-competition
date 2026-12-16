"use strict";

const activities = (() => {
  const path = "/api/staff/activities";
  const tabs = ["upcoming", "others", "history"];
  const dialog = document.getElementById("activities");
  let a, report, polling = false, pendingDate;

  function element(tag, text, style) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (style) node.className = style;
    return node;
  }

  function button(text, action, style = "light") {
    const node = element("button", text, style);
    node.type = "button";
    node.onclick = action;
    return node;
  }

  function source(name, url) {
    if (!url || !url.startsWith("https://")) return element("span", name);
    const link = element("a", name + " ↗");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }

  function close() {
    dialog.close();
    dialog.replaceChildren();
    report = null;
    if (!staffActive) pendingDate = null;
  }

  function frame(title) {
    const form = element("form");
    form.autocomplete = "off";
    form.method = "dialog";
    const header = element("div", null, "act-header");
    const heading = element("h2", title);
    heading.id = "act-title";
    const exit = button("×", close, "act-close");
    exit.setAttribute("aria-label", t.desk.close);
    header.append(heading, exit);
    const body = element("div", null, "act-body");
    const bottom = element("div", null, "act-bottom");
    const error = element("p", null, "act-error");
    error.setAttribute("role", "alert");
    const actions = element("div", null, "act-actions");
    bottom.append(error, actions);
    form.append(header, body, bottom);
    dialog.replaceChildren(form);
    if (!dialog.open) dialog.showModal();
    else exit.focus({preventScroll:true});

    async function run(action) {
      if (form.inert) return;
      error.textContent = "";
      form.inert = true;
      try {
        await action();
      } catch (err) {
        error.textContent = err.message;
      } finally {
        form.inert = false;
      }
    }
    return {form, body, actions, error, run};
  }

  function card(item, tab) {
    const row = element("article");
    const when = element("div", null, "act-date");
    const multiple = item.end_date && item.end_date !== item.date;
    when.append(element("b", item.date));
    if (multiple) when.append(element("b", "– " + item.end_date));
    const time = item.time ? (multiple ? a.firstShow + " " : "") + item.time : a.timeUnknown;
    when.append(element("span", time));
    const detail = element("div");
    const head = element("div", null, "act-row");
    head.append(element("strong", item.title));
    if (item.cancelled) head.append(element("span", a.cancelled, "badge failed"));
    const distance = item.distance_km == null ? a.distanceUnknown : item.distance_km + " " + a.km;
    const meta = element("div", null, "act-row");
    meta.append(element("small", item.category_label), source(item.source, item.source_url));
    if (multiple) meta.append(element("small", a.scheduleHint));
    detail.append(head, element("p", item.venue + " · " + distance), meta);
    row.append(when, detail);
    if (tab !== "reminder") row.append(button(a.edit, () => edit(tab, item), "link"));
    return row;
  }

  function queryStatus(body) {
    const stamp = value => value.slice(0, 16).replace("T", " ");
    const {last_query, sources} = report;
    const info = element("details");
    const label = last_query ? a.lastQuery + " " + stamp(last_query) : a.waiting;
    info.append(element("summary", a.sources + " · " + label));
    for (const s of sources) {
      const row = element("div", null, "act-row");
      row.append(source(s.name, s.url), element("span", a[s.status]));
      if (s.last_success) row.append(element("small", a.lastSuccess + " " + stamp(s.last_success)));
      info.append(row);
    }
    body.append(info);
    if (sources.some(s => s.status === "failed")) body.append(element("p", a.failure, "act-warning"));
  }

  function list(tab, message) {
    const popup = tab === "reminder";
    const {form, body, actions, error, run} = frame(popup ? a.reminder : a.title);
    const {days, radius_km} = report.settings;
    if (message) body.append(element("p", message, "act-info"));
    if (!popup) {
      const filters = element("div", null, "act-tabs");
      for (const key of tabs) {
        const filter = button(a[key] + " " + report[key].length, () => list(key), "");
        filter.setAttribute("aria-pressed", String(tab === key));
        filters.append(filter);
      }
      body.append(filters);
    }
    const scope = a.scope.replace("{days}", days).replace("{km}", radius_km)
      + (popup ? " · " + a.total.replace("{count}", report.upcoming.length) : "");
    if (tab !== "history") body.append(element("p", tab === "others" ? a.othersHint : scope, "act-scope"));
    queryStatus(body);
    const items = popup ? report.upcoming.slice(0, 3) : report[tab];
    for (const item of items) body.append(card(item, tab));
    if (!items.length) {
      const empty = {upcoming:a.noUpcoming, others:a.noOthers, history:a.noHistory};
      const stale = report.sources.some(s => s.status !== "ok");
      body.append(element("p", stale ? a.noCache : empty[tab], "empty"));
    }
    if (popup) {
      body.append(element("p", a.advice, "act-info"));
      function answer(action) {
        return run(async () => {
          await staffRequest(path + "/reminder", "POST", {action});
          if (!form.isConnected) return;
          close();
          if (action === "later") notify(a.snoozed);
        });
      }
      actions.append(button(a.dismiss, () => answer("dismiss"), "link"),
        button(a.later, () => answer("later")), button(a.more, () => list("upcoming"), "primary"));
      return;
    }
    const query = button(a.query, async () => {
      query.disabled = true;
      query.textContent = a.querying;
      error.textContent = "";
      try {
        const result = await staffRequest(path + "/refresh", "POST");
        if (!form.isConnected) return;
        report = result;
        list(tab);
      } catch (err) {
        error.textContent = err.message;
      } finally {
        query.textContent = a.query;
        query.disabled = false;
      }
    });
    actions.append(button(a.settings, settings, "link"), query, button(a.create, () => edit(tab), "primary"));
  }

  function editor(title, values, back) {
    const {form, body, actions, run} = frame(title);
    const fields = element("div", null, "act-fields");
    body.append(fields);
    const submit = element("button", t.apply, "primary");
    submit.type = "submit";
    actions.append(button(t.back, back), submit);
    function field(name, type, options = {}) {
      const label = element("label", a.fields[name]);
      const input = element(type === "select" ? "select" : "input");
      if (type === "select") {
        for (const [key, text] of Object.entries(a.types)) input.add(new Option(text, key));
      } else input.type = type;
      Object.assign(input, {name, required:type !== "checkbox"}, options);
      if (type === "checkbox") {
        label.className = "toggle";
        input.checked = values[name];
      } else {
        if (type === "text") label.className = "wide";
        input.value = values[name] ?? "";
      }
      label.append(input);
      fields.append(label);
    }
    function save(callback) {
      form.onsubmit = event => {
        event.preventDefault();
        const payload = {};
        for (const input of fields.querySelectorAll("input, select")) {
          if (input.name === "categories") continue;
          if (input.type === "checkbox") payload[input.name] = input.checked;
          else if (input.type === "number") payload[input.name] = input.value ? input.valueAsNumber : null;
          else payload[input.name] = input.value.trim() || null;
        }
        run(() => callback(payload));
      };
    }
    return {form, fields, field, save};
  }

  function settings() {
    const s = report.settings;
    const {form, field, fields, save} = editor(a.settings, s, () => list("upcoming"));
    fields.append(element("h3", a.search), element("p", a.schedule));
    field("auto_query", "checkbox");
    field("query_time", "time");
    field("popup_enabled", "checkbox");
    field("popup_time", "time");
    fields.append(element("h3", a.range));
    field("days", "number", {min:1, max:30});
    field("radius_km", "number", {min:1, max:100});
    const categories = element("fieldset", null, "wide");
    categories.append(element("legend", a.categories));
    for (const [value, text] of Object.entries(a.types)) {
      const label = element("label");
      const input = element("input");
      Object.assign(input, {name:"categories", type:"checkbox", value, checked:s.categories.includes(value)});
      label.append(input, text);
      categories.append(label);
    }
    fields.append(categories, element("h3", a.forecast), element("p", a.rule));
    field("holiday_enabled", "checkbox");
    field("holiday_factor", "number", {min:1, max:3, step:0.01});
    save(async payload => {
      payload.categories = new FormData(form).getAll("categories");
      if (!payload.categories.length) throw new Error(a.selectCategory);
      await staffRequest("/api/staff/settings", "PUT", payload);
      if (!form.isConnected) return;
      close();
      notify(a.updated);
      refresh(true);
    });
  }

  function edit(tab, item) {
    const initial = item ? {...item} : {date:report.today, category:report.settings.categories[0]};
    if (initial.date === initial.end_date) initial.end_date = null;
    const {form, field, fields, save} = editor(item ? a.edit : a.create, initial, () => list(tab));
    if (item?.source_url) fields.append(element("p", a.correction, "act-warning"));
    field("title", "text", {maxLength:120, pattern:".*\\S.*"});
    field("venue", "text", {maxLength:100, pattern:".*\\S.*"});
    field("date", "date", {max:"9999-12-31"});
    field("end_date", "date", {required:false, min:initial.date, max:"9999-12-31"});
    form.elements.date.onchange = () => { form.elements.end_date.min = form.elements.date.value; };
    field("time", "time", {required:false});
    field("category", "select");
    field("distance_km", "number", {min:0, max:999, step:0.1, required:false});
    fields.append(element("p", a.distanceHint));
    if (item) field("cancelled", "checkbox");
    save(async payload => {
      if (!item) payload.cancelled = false;
      const result = item ? await staffRequest(path + "/" + item.id, "PUT", payload)
        : await staffRequest(path + "/manual", "POST", payload);
      if (form.isConnected) await load("upcoming", result.id);
    });
  }

  async function load(tab, savedId) {
    const {form, body} = frame(tab === "settings" ? a.settings : a.title);
    body.append(element("p", a.loading, "empty"));
    try {
      const result = await staffRequest(path);
      if (!form.isConnected) return;
      report = result;
      if (tab === "settings") return settings();
      if (savedId != null) {
        const target = tabs.find(key => report[key].some(item => item.id === savedId));
        return list(target || tab, a.saved);
      }
      list(tab);
    } catch (err) {
      body.textContent = err.message;
    }
  }

  function open(tab) {
    requireLogin(() => load(tab));
  }

  function ready() {
    return staffActive && !document.hidden && !document.querySelector("dialog[open]");
  }

  async function poll() {
    if (polling || !ready()) return;
    polling = true;
    try {
      const result = await staffRequest(path);
      if (!ready() || !result.settings.popup_enabled || !result.upcoming.length) return;
      if (pendingDate !== result.today) {
        if (!result.reminder_due) return;
        const claimed = await staffRequest(path + "/reminder", "POST", {action:"show"});
        if (!claimed.show || !staffActive) return;
        pendingDate = result.today;
      }
      // A front-desk form might have opened while claiming the reminder.
      if (!ready()) return;
      pendingDate = null;
      report = result;
      list("reminder");
    } catch {
      // Retry on the next session poll without interrupting front-desk work.
    } finally {
      polling = false;
    }
  }

  function bind() {
    a = t.activities;
    $("nearby").onclick = () => open("upcoming");
    $("settings").onclick = () => open("settings");
    dialog.setAttribute("aria-labelledby", "act-title");
    dialog.oncancel = event => {
      event.preventDefault();
      if (!dialog.querySelector("form")?.inert) close();
    };
    window.addEventListener("pagehide", close);
  }

  return {bind, open, poll, close};
})();
