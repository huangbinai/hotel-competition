"use strict";

const $ = id => document.getElementById(id);
const pretty = value => JSON.stringify(value, null, 2);
const page = document.querySelector("article");
let ui, t, fields, endpoints, lastClaim;

function escaped(text) {
  const node = document.createElement("span");
  node.textContent = String(text);
  return node.innerHTML;
}

function table(headers, rows, kind = "") {
  const heading = headers.map(h => `<th>${h}</th>`).join("");
  const body = rows.map(row => {
    const cells = row.map((value, i) => {
      const code = i === 0 || (kind === "params" && i === 5) || (kind === "errors" && i === 1);
      return `<td data-caption="${headers[i]}">${code ? `<code>${escaped(value)}</code>` : escaped(value)}</td>`;
    });
    return `<tr>${cells.join("")}</tr>`;
  });
  return `<div class="table"><table class="${kind}"><thead><tr>${heading}</tr></thead><tbody>${body.join("")}</tbody></table></div>`;
}

function methodLabel(ep) {
  return `${ep.method} ${t[ep.method.toLowerCase() + "Method"]}`;
}

function method(ep) {
  return `<span class="method ${ep.method}">${methodLabel(ep)}</span>`;
}

function routeId(ep) {
  return ep.method === "PUT" ? ep.method + ep.path : ep.path;
}

function menu() {
  const q = $("search").value.trim().toLowerCase();
  let group, html = "";
  for (const ep of endpoints) {
    if (![methodLabel(ep), ep.group, ep.title, ep.path, ...ep.params.map(x => x[0])]
        .some(s => s.toLowerCase().includes(q))) continue;
    if (group !== ep.group) {
      group = ep.group;
      html += `<p>${group}</p>`;
    }
    const id = routeId(ep);
    html += `<a href="#${id}" class="${id === $("jump").value ? "active" : ""}">${method(ep)}${ep.title}</a>`;
  }
  document.querySelector("nav").innerHTML = html || `<p>${t.none}</p>`;
}

function selectEndpoint() {
  const ep = endpoints.find(x => routeId(x) === location.hash.slice(1)) || endpoints[0];
  $("jump").value = routeId(ep);
  menu();
  const pathParams = ep.params.filter(row => row[1] === t.path);
  const queryParams = ep.params.filter(row => row[1] === t.query);
  const post = ep.method === "POST";
  const receipt = ep.path.endsWith("/ack") && lastClaim;
  const variants = ep.variants || [];
  const requestExample = ep.body
    ? `<details><summary>${t.requestExample}</summary><pre>${escaped(pretty(ep.body))}</pre></details>` : "";
  page.innerHTML = `
    <div class="line"><h2>${ep.title}</h2>${ep.referenceOnly
      ? `<span class="reference">${t.referenceOnly}</span>`
      : `<a id="go" href="#test">${t.try} ↓</a>`}</div>
    <div class="route">${method(ep)}<code>${escaped(location.origin + ep.path)}</code></div>
    <p>${ep.description}</p>
    ${ep.referenceOnly ? `<p class="tip">${t.staffInfo}</p>` : ""}
    <h3>${t.inputs}</h3>
    ${ep.params.length ? table(t.params, ep.params, "params") : `<p>${t.noInput}</p>`}
    ${variants.length ? `<h4>${t.variant}</h4><div class="variants">${variants.map(v =>
      `<button>${v.title}</button>`).join("")}</div><p id="scenario"></p>` : ""}
    ${ep.referenceOnly ? requestExample : `
    <h3 id="test">${t.try}</h3>
    <form class="try">
      ${post ? `<p class="warning">${t.postHint}</p>` : ""}
      ${[...pathParams,...queryParams].map(([name]) => `<label>${name}<input name="${name}" autocomplete="off"></label>`).join("")}
      ${post ? `<label>${t.body}<textarea spellcheck="false" id="payload"></textarea></label>` : ""}
      ${receipt ? `<p class="tip">${t.claimInfo}</p>` : ""}
      <div class="line">
        <button class="primary" id="send">${t.send}</button>
        ${variants.length ? `<button type="button" id="renew">${t.newEvent}</button>` : ""}
        ${ep.params.length || post ? `<button type="button" id="restore">${t.restore}</button>` : ""}
      </div>
      <p role="status" id="result"></p><pre hidden id="response"></pre>
    </form>`}
    <h3>${t.output} · 200</h3>
    ${ep.returns.length ? table(t.fields, ep.returns) : ""}
    ${ep.refs.map(ref => `<h4>${t[ref]}</h4>${table(t.fields, fields[ref])}`).join("")}
    <details><summary>${t.example}</summary><pre>${escaped(pretty(ep.example))}</pre></details>
    ${ep.errors.length ? `<h3>${t.problems}</h3><p class="tip">${t.errorDescription}</p>${table(t.errors, ep.errors, "errors")}` : ""}
    <p class="bottom">${ui.address} · ${t.info}</p>`;

  window.scrollTo(0, 0);
  if (ep.referenceOnly) return;
  const form = page.querySelector("form");
  const result = $("result"), response = $("response"), send = $("send");
  const tabs = [...page.querySelectorAll(".variants button")];
  let scenario = 0;
  function restore() {
    for (const [name,,,,, value] of pathParams) form.elements[name].value = receipt ? receipt.task_id : value;
    for (const [name] of queryParams) form.elements[name].value = "";
    if (post) {
      const body = {...(variants[scenario]?.body || ep.body)};
      if (receipt) body.claim_token = receipt.claim_token;
      $("payload").value = pretty(body);
      $("payload").rows = Math.max(3, $("payload").value.split("\n").length);
    }
    if (variants.length) {
      $("scenario").textContent = variants[scenario].description;
      tabs.forEach((el, i) => el.classList.toggle("active", i === scenario));
    }
    result.textContent = "";
    response.hidden = true;
  }
  tabs.forEach((el, i) => { el.onclick = () => { scenario = i; restore(); }; });
  if ($("restore")) $("restore").onclick = restore;
  $("go").onclick = e => { e.preventDefault(); $("test").scrollIntoView(); };
  restore();

  function bodyValue() {
    try {
      const obj = JSON.parse($("payload").value);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) return obj;
    } catch {}
    result.className = "bad";
    result.textContent = t.badBody;
  }
  if (variants.length) $("renew").onclick = () => {
    const body = bodyValue();
    if (!body) return;
    body.event_id = eventId();
    $("payload").value = pretty(body);
    result.textContent = "";
    response.hidden = true;
  };

  form.onsubmit = async e => {
    e.preventDefault();
    response.hidden = true;
    result.className = "bad";
    let path = ep.path;
    for (const [name] of pathParams) {
      const value = form.elements[name].value.trim();
      if (!value || value === "." || value === "..") {
        result.textContent = t.missing;
        return;
      }
      path = path.replace(`{${name}}`, () => encodeURIComponent(value));
    }
    const options = {method:ep.method, cache:"no-store"};
    const params = new URLSearchParams();
    for (const [name] of queryParams) {
      const value = form.elements[name].value.trim();
      if (value) params.set(name, value);
    }
    if (params.toString()) path += "?" + params;
    if (post) {
      const body = bodyValue();
      if (!body) return;
      if (ep.path.endsWith("/reset") && body.confirm === true && !confirm(t.confirm)) return;
      options.headers = {"Content-Type":"application/json"};
      options.body = JSON.stringify(body);
    }
    send.disabled = true;
    result.className = "";
    result.textContent = t.submitted;
    try {
      const res = await fetch(path, options);
      const content = await res.json();
      if (res.ok && path.endsWith("/claim")) lastClaim = content.task;
      if (res.ok && (path.endsWith("/ack") || path.endsWith("/reset"))) lastClaim = null;
      const error = ep.errors.find(row => row[1] === content.detail);
      result.className = res.ok ? "" : "bad";
      result.textContent = `${res.status} · ${res.ok ? t.success : (error?.[2] || t.requestError)}`;
      response.textContent = pretty(content);
      response.hidden = false;
    } catch {
      result.textContent = t.unavailable;
      result.className = "bad";
    } finally {
      send.disabled = false;
    }
  };
}

async function start() {
  const [labels, api] = await Promise.all(["zh.json", "api.zh.json"].map(async file =>
    (await fetch(`/static/i18n/${file}`, {cache:"no-store"})).json()));
  ui = labels;
  t = {...ui.api, ...api.staffLabels};
  fields = api.fields;
  endpoints = api.endpoints.concat(api.staff.map(ep => ({
    ...ep, referenceOnly:true,
    params:ep.orderForm
      ? ep.params.concat(api.staffOrderParams.map(row => [...row, ep.body[row[0]]]))
      : ep.params,
  })));
  $("home").textContent = t.home;
  $("brand").textContent = ui.brand;
  $("schema").textContent = t.schema;
  document.title = t.title + " · " + ui.brand;
  document.querySelector("h1").textContent = t.title + ` (${endpoints.length})`;
  $("search").placeholder = t.search;
  $("search").setAttribute("aria-label", t.search);
  $("search").oninput = menu;
  $("jump").setAttribute("aria-label", t.title);
  for (const ep of endpoints) $("jump").add(new Option(`${methodLabel(ep)} · ${ep.title}`, routeId(ep)));
  $("jump").onchange = () => { location.hash = $("jump").value; };
  window.addEventListener("hashchange", selectEndpoint);
  selectEndpoint();
  $("loading").hidden = true;
  document.querySelector("main").hidden = false;
}

start().catch(() => { $("loading").textContent = $("failed").textContent; });
