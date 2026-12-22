const FILTER_DELAY_MS = 250;
const SIZE_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"];

const byId = (id) => document.getElementById(id);

let connections = [];
let folder = { connection: "", bucket: "", prefix: "" };
let bucketRequests = new AbortController();
let listing = { prefix: "", nextToken: null, requests: new AbortController() };
let detailRequests = new AbortController();
let selectedPath = "";
let filterTimer;

function apiUrl(endpoint, params = {}) {
  return `/api/${endpoint}?${new URLSearchParams({ connection: folder.connection, ...params })}`;
}

async function fetchJson(url, options = {}) {
  const { signal } = options;
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error("Cannot reach the S3 browser server. Check that it is still running.");
  }
  const body = await response.json().catch(() => null);
  if (signal?.aborted) throw new DOMException("Superseded", "AbortError");
  if (!response.ok || !body) {
    throw new Error(body?.error ?? `The server returned HTTP ${response.status}.`);
  }
  return body;
}

function element(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

function showError(target, message) {
  target.textContent = message;
  target.hidden = !message;
}

function formatSize(bytes) {
  let size = bytes;
  let unit = 0;
  while (size >= 1024 && unit < SIZE_UNITS.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? size : size.toFixed(1)} ${SIZE_UNITS[unit]}`;
}

function formatTime(timestamp) {
  return new Date(timestamp).toLocaleString();
}

function folderUrl(bucket, prefix = "") {
  return `#${new URLSearchParams({ connection: folder.connection, bucket, prefix })}`;
}

function connectionUrl(id) {
  return `#${new URLSearchParams({ connection: id })}`;
}

async function loadConnections() {
  try {
    connections = await fetchJson("/api/connections");
    showError(byId("connection-error"), "");
  } catch (error) {
    showError(byId("connection-error"), error.message);
  }
  byId("connection").replaceChildren(
    ...connections.map(({ id, name }) => element("option", { value: id, textContent: name })),
  );
  byId("connection").disabled = connections.length === 0;
}

function sendConnection(method, id, form) {
  return fetchJson(id ? `/api/connections/${encodeURIComponent(id)}` : "/api/connections", {
    method,
    headers: { "Content-Type": "application/json" },
    body: form && JSON.stringify(form),
  });
}

function openConnectionDialog(connection) {
  const form = byId("connection-form");
  const { elements } = form;
  form.reset();
  form.dataset.connectionId = connection?.id ?? "";
  elements.name.value = connection?.name ?? "";
  elements.endpoint_url.value = connection?.endpoint_url ?? "";
  elements.region.value = connection?.region ?? "us-east-1";
  elements.access_key_id.value = connection?.access_key_id ?? "";
  elements.force_path_style.checked = connection?.force_path_style ?? true;
  elements.secret_access_key.required = !connection;
  elements.secret_access_key.placeholder = connection ? "Leave empty to keep the saved key" : "";
  byId("connection-title").textContent = connection ? "Edit connection" : "Add connection";
  byId("delete-connection").hidden = !connection;
  showError(byId("form-error"), "");
  byId("connection-dialog").showModal();
}

async function submitConnection(event) {
  event.preventDefault();
  const form = byId("connection-form");
  const { elements } = form;
  const id = form.dataset.connectionId;
  await changeConnections(async () => {
    const saved = await sendConnection(id ? "PUT" : "POST", id, {
      name: elements.name.value,
      endpoint_url: elements.endpoint_url.value,
      region: elements.region.value,
      access_key_id: elements.access_key_id.value,
      secret_access_key: elements.secret_access_key.value,
      force_path_style: elements.force_path_style.checked,
    });
    return saved.id;
  });
}

async function deleteConnection() {
  const id = byId("connection-form").dataset.connectionId;
  const { name } = connections.find((connection) => connection.id === id);
  if (!confirm(`Delete the connection "${name}"? Its buckets and objects are not affected.`)) return;
  await changeConnections(async () => {
    await sendConnection("DELETE", id);
    return "";
  });
}

async function changeConnections(change) {
  const buttons = byId("connection-form").querySelectorAll("button");
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const nextId = await change();
    byId("connection-form").reset();
    byId("connection-dialog").close();
    await loadConnections();
    history.pushState(null, "", nextId ? connectionUrl(nextId) : "#");
    folder.connection = null;
    openFolderFromUrl();
  } catch (error) {
    showError(byId("form-error"), error.message);
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

async function loadBuckets() {
  const status = byId("bucket-status");
  bucketRequests.abort();
  bucketRequests = new AbortController();
  byId("bucket-list").replaceChildren();
  status.className = "";
  status.textContent = "";
  if (!folder.connection) return;

  status.textContent = "Loading…";
  try {
    const { buckets } = await fetchJson(apiUrl("buckets"), { signal: bucketRequests.signal });
    byId("bucket-list").replaceChildren(
      ...buckets.map((name) => element("li", {}, element("a", { href: folderUrl(name), textContent: name }))),
    );
    status.textContent = buckets.length ? "" : "No buckets.";
    markCurrentBucket();
  } catch (error) {
    if (error.name === "AbortError") return;
    status.textContent = error.message;
    status.className = "error";
  }
}

function markCurrentBucket() {
  for (const link of byId("bucket-list").querySelectorAll("a")) {
    link.toggleAttribute("aria-current", link.textContent === folder.bucket);
  }
}

function renderBreadcrumbs() {
  const { bucket, prefix } = folder;
  const segments = prefix.split("/").slice(0, -1);
  const crumbs = [{ name: bucket, prefix: "" }];
  segments.forEach((name, index) => {
    crumbs.push({ name, prefix: `${segments.slice(0, index + 1).join("/")}/` });
  });

  const breadcrumbs = byId("breadcrumbs");
  breadcrumbs.replaceChildren("s3://");
  if (!bucket) return;
  crumbs.forEach((crumb, index) => {
    const link = element("a", { href: folderUrl(bucket, crumb.prefix), textContent: crumb.name || "(no name)" });
    if (index === crumbs.length - 1) link.setAttribute("aria-current", "location");
    breadcrumbs.append(link, "/");
  });
}

function folderRow(prefix) {
  const name = prefix.slice(folder.prefix.length);
  const link = element("a", { href: folderUrl(folder.bucket, prefix), textContent: name });
  return element("tr", {}, element("td", {}, link), element("td"), element("td"), element("td"));
}

function objectRow(object) {
  const name = element("button", {
    type: "button",
    className: "object-name",
    textContent: object.key.slice(folder.prefix.length),
  });
  const row = element(
    "tr",
    {},
    element("td", {}, name),
    element("td", { className: "number", textContent: formatSize(object.size), title: `${object.size} bytes` }),
    element("td", { textContent: formatTime(object.last_modified) }),
    element("td", {}, element("span", { className: "etag", textContent: object.etag, title: object.etag })),
  );
  name.addEventListener("click", () => {
    closeDetails();
    row.classList.add("selected");
    openDetails(folder.bucket, object.key);
  });
  return row;
}

function startListing() {
  listing.requests.abort();
  listing = {
    prefix: folder.prefix + byId("filter").value,
    nextToken: null,
    requests: new AbortController(),
  };
  byId("folder-rows").replaceChildren();
  byId("object-rows").replaceChildren();
  byId("listing").hidden = true;
  byId("load-more").hidden = true;
  loadPage();
}

async function loadPage() {
  const { prefix, nextToken, requests } = listing;
  const status = byId("listing-status");
  const loadMore = byId("load-more");
  const params = { bucket: folder.bucket, prefix };
  if (nextToken) params.continuation_token = nextToken;

  showError(byId("listing-error"), "");
  status.textContent = "Loading…";
  loadMore.disabled = true;
  try {
    const page = await fetchJson(apiUrl("objects", params), { signal: requests.signal });
    listing.nextToken = page.next_token;
    byId("folder-rows").append(...page.folders.map(folderRow));
    byId("object-rows").append(...page.objects.map(objectRow));
    loadMore.hidden = !page.next_token;
    showListingCount();
  } catch (error) {
    if (error.name === "AbortError") return;
    status.textContent = "";
    showError(byId("listing-error"), error.message);
  }
  loadMore.disabled = false;
}

function showListingCount() {
  const count = byId("folder-rows").rows.length + byId("object-rows").rows.length;
  byId("listing").hidden = count === 0;
  let message = `${count} ${count === 1 ? "item" : "items"}`;
  if (listing.nextToken) message += " loaded, more available";
  else if (count === 0) message = byId("filter").value ? "Nothing here starts with that prefix." : "This folder is empty.";
  byId("listing-status").textContent = message;
}

function closeDetails() {
  detailRequests.abort();
  byId("details").hidden = true;
  byId("preview").replaceChildren();
  document.querySelector("tr.selected")?.classList.remove("selected");
}

function openDetails(bucket, key) {
  detailRequests = new AbortController();
  selectedPath = `s3://${bucket}/${key}`;
  byId("details-name").textContent = key.slice(folder.prefix.length);
  byId("download").href = apiUrl("download", { bucket, key });
  byId("copy-status").textContent = "";
  byId("metadata").replaceChildren();
  byId("details").hidden = false;
  byId("details").scrollTop = 0;
  loadMetadata(bucket, key, detailRequests.signal);
  loadPreview(bucket, key, detailRequests.signal);
}

async function loadMetadata(bucket, key, signal) {
  showError(byId("details-error"), "");
  try {
    const object = await fetchJson(apiUrl("object", { bucket, key }), { signal });
    const fields = [
      ["Path", `s3://${bucket}/${key}`],
      ["Content type", object.content_type || "Not set"],
      ["Size", `${formatSize(object.size)} (${object.size.toLocaleString()} bytes)`],
      ["Last modified", formatTime(object.last_modified)],
      ["ETag", object.etag],
    ];
    if (object.content_encoding) fields.push(["Content encoding", object.content_encoding]);
    for (const [name, value] of Object.entries(object.user_metadata)) {
      fields.push([`x-amz-meta-${name}`, value]);
    }
    byId("metadata").replaceChildren(
      ...fields.flatMap(([name, value]) => [
        element("dt", { textContent: name }),
        element("dd", { textContent: value }),
      ]),
    );
  } catch (error) {
    if (error.name !== "AbortError") showError(byId("details-error"), error.message);
  }
}

async function loadPreview(bucket, key, signal) {
  const note = byId("preview-note");
  note.textContent = "Loading…";
  try {
    const preview = await fetchJson(apiUrl("preview", { bucket, key }), { signal });
    note.textContent = previewNote(preview);
    if (preview.kind === "image") {
      const image = element("img", { alt: `Preview of ${key}` });
      image.addEventListener("error", () => {
        if (!signal.aborted) note.textContent = "The image could not be displayed.";
      });
      image.src = apiUrl("image", { bucket, key });
      byId("preview").replaceChildren(image);
    } else if (preview.kind !== "empty") {
      byId("preview").replaceChildren(element("pre", { className: preview.kind, textContent: preview.content }));
    }
  } catch (error) {
    if (error.name !== "AbortError") note.textContent = `No preview. ${error.message}`;
  }
}

function previewNote(preview) {
  if (preview.kind === "empty") return "This object is empty.";
  if (preview.truncated) return `Showing the first ${preview.limit / 1024} KB.`;
  return "";
}

async function copySelectedPath() {
  const status = byId("copy-status");
  try {
    await navigator.clipboard.writeText(selectedPath);
    status.textContent = "Copied";
  } catch {
    status.textContent = "The browser blocked copying. Select the path below instead.";
  }
}

function openFolderFromUrl() {
  clearTimeout(filterTimer);
  const params = new URLSearchParams(location.hash.slice(1));
  const previousConnection = folder.connection;
  folder = {
    connection: params.get("connection") ?? connections[0]?.id ?? "",
    bucket: params.get("bucket") ?? "",
    prefix: params.get("prefix") ?? "",
  };
  if (folder.connection && !params.has("connection")) {
    history.replaceState(null, "", folder.bucket ? folderUrl(folder.bucket, folder.prefix) : connectionUrl(folder.connection));
  }
  byId("connection").value = folder.connection;
  byId("edit-connection").disabled = byId("connection").selectedIndex === -1;
  if (folder.connection !== previousConnection) loadBuckets();
  byId("filter").value = "";
  byId("filter").hidden = !folder.bucket;
  document.title = folder.bucket ? `${folder.bucket}/${folder.prefix}` : "S3 browser";
  closeDetails();
  renderBreadcrumbs();
  markCurrentBucket();
  if (folder.connection && folder.bucket) {
    startListing();
  } else {
    listing.requests.abort();
    byId("listing").hidden = true;
    byId("load-more").hidden = true;
    showError(byId("listing-error"), "");
    byId("listing-status").textContent = folder.connection
      ? "Choose a bucket."
      : "Add a connection to start browsing.";
  }
}

byId("filter").addEventListener("input", () => {
  clearTimeout(filterTimer);
  filterTimer = setTimeout(() => {
    closeDetails();
    startListing();
  }, FILTER_DELAY_MS);
});
byId("load-more").addEventListener("click", loadPage);
byId("close-details").addEventListener("click", closeDetails);
byId("copy-path").addEventListener("click", copySelectedPath);
byId("connection").addEventListener("change", (event) => {
  location.hash = connectionUrl(event.target.value);
});
byId("add-connection").addEventListener("click", () => openConnectionDialog());
byId("edit-connection").addEventListener("click", () => {
  openConnectionDialog(connections.find(({ id }) => id === folder.connection));
});
byId("connection-form").addEventListener("submit", submitConnection);
byId("cancel-connection").addEventListener("click", () => byId("connection-dialog").close());
byId("delete-connection").addEventListener("click", deleteConnection);
window.addEventListener("hashchange", openFolderFromUrl);

loadConnections().then(openFolderFromUrl);
