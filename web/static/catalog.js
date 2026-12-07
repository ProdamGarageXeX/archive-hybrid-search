"use strict";

const el = (id) => document.getElementById(id);
const filterNames = ["year_from", "year_to", "doc_type", "person", "place"];
const facetValues = {doc_type: [], person: [], place: []};
const facetMenus = {};
const hiddenFacets = {person: [], place: []};
let key = "";
let model = "";
let savedModels = [];
let modelsRequest;
let sequence = 0;
let current;
let reading;
const topicRequests = new Map();
const uploadQueue = [];
let uploading = false;

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (className) element.className = className;
  return element;
}

async function request(path, options) {
  let response;
  try { response = await fetch(path, options); }
  catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error("Сервер недоступен. Проверьте подключение.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || "Сервис сейчас недоступен.");
  return data;
}

function answerBlocks(text) {
  const blocks = [];
  let paragraph = [];
  let list;
  let nextNumber;
  function finishParagraph() {
    if (paragraph.length) blocks.push(node("p", paragraph.join("\n")));
    paragraph = [];
  }
  for (const line of text.split("\n")) {
    const item = /^(\d{1,2})\.\s+(.+)$/.exec(line.trim());
    if (item) {
      finishParagraph();
      const number = Number(item[1]);
      if (!list || number !== nextNumber) {
        list = node("ol");
        list.start = number;
        blocks.push(list);
      }
      list.append(node("li", item[2]));
      nextNumber = number + 1;
    } else if (line.trim()) {
      list = undefined;
      paragraph.push(line);
    } else {
      finishParagraph();
    }
  }
  finishParagraph();
  return blocks;
}

function choose(filter, value) {
  el(filter).value = value;
  el(filter).setCustomValidity("");
  el("search-form").requestSubmit();
}

function renderCard(item) {
  const li = node("li", undefined, "card");
  const excerpt = node("button", item.excerpt, "link excerpt");
  excerpt.type = "button";
  excerpt.title = "Открыть фрагмент целиком";
  excerpt.addEventListener("click", () => openFragment(item));
  const paragraph = node("p");
  paragraph.append(excerpt);
  li.append(paragraph);
  for (const [field, filter, label] of [["persons", "person", "Персоны"], ["places", "place", "Места"]]) {
    const values = item.entities[field];
    if (!values.length) continue;
    const tags = node("p", label + " · ", "tags");
    for (const value of values) {
      const button = node("button", value, "link");
      button.type = "button";
      button.addEventListener("click", () => choose(filter, value));
      tags.append(button);
    }
    li.append(tags);
  }
  li.append(node("p", sourceLabel(item, item.position), "meta source"));
  return li;
}

function sourceLabel(item, position) {
  const file = item.source.replace(/\.docx$/i, "").replaceAll("_", " ");
  return ["Источник: " + item.title, file, item.date, "фрагмент " + (position + 1)]
    .filter(Boolean).join(" · ");
}

let currentFragment = null;
let currentReadingMode = "normalized";

function readingMode(mode) {
  currentReadingMode = mode;
  el("normalized-panel").hidden = mode === "original";
  el("original-panel").hidden = mode === "normalized";
  el("reading-columns").classList.toggle("compare", mode === "compare");
  for (const button of el("reading-modes").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
  }
}

async function openFragment(item, resetMode = true) {
  const dialog = el("fragment");
  reading?.abort();
  const controller = new AbortController();
  reading = controller;
  el("fragment-heading").textContent = "Фрагмент";
  el("fragment-content").hidden = true;
  el("fragment-status").textContent = "Загружаем фрагмент…";
  if (!dialog.open) dialog.showModal();
  try {
    const data = await request("/fragments/" + encodeURIComponent(item.id) + "/" + item.position,
      {signal: controller.signal});
    if (controller.signal.aborted) return;
    const total = data.total_chunks || 1;
    currentFragment = {id: item.id, position: item.position, date: item.date, total};
    el("normalized-text").textContent = data.normalized;
    el("original-text").textContent = data.original;
    el("fragment-source").textContent = sourceLabel({...data, date: item.date}, item.position);
    el("fragment-pos").textContent = "Фрагмент " + (item.position + 1) + " из " + total;
    el("fragment-prev").disabled = item.position <= 0;
    el("fragment-next").disabled = item.position + 1 >= total;
    el("fragment-nav").hidden = total <= 1;
    readingMode(resetMode ? "normalized" : currentReadingMode);
    el("fragment-status").textContent = "";
    el("fragment-content").hidden = false;
  } catch (error) {
    if (!controller.signal.aborted) el("fragment-status").textContent = error.message;
  }
}

for (const button of el("reading-modes").querySelectorAll("button")) {
  button.addEventListener("click", () => readingMode(button.dataset.mode));
}
el("fragment-prev").addEventListener("click", () => {
  if (currentFragment && currentFragment.position > 0) {
    openFragment({...currentFragment, position: currentFragment.position - 1}, false);
  }
});
el("fragment-next").addEventListener("click", () => {
  if (currentFragment && currentFragment.position + 1 < currentFragment.total) {
    openFragment({...currentFragment, position: currentFragment.position + 1}, false);
  }
});
el("fragment").addEventListener("close", () => {
  if (!el("fragment").open) reading?.abort();
});

function folded(text) {
  return text.toLocaleLowerCase("ru").normalize("NFC").replaceAll("ё", "е").trim();
}

function suggestions(id, text) {
  const terms = folded(text).split(/\s+/).filter(Boolean);
  return facetValues[id].map(value => {
    const label = folded(value);
    const words = label.split(/[\s-]+/);
    const rank = terms.reduce((sum, term) => sum + (label.startsWith(term) ? 0
      : words.some(word => word.startsWith(term)) ? 1 : label.includes(term) ? 2 : Infinity), 0);
    return {value, rank};
  }).filter(item => Number.isFinite(item.rank))
    .sort((a, b) => a.rank - b.rank || a.value.localeCompare(b.value, "ru"))
    .slice(0, 8).map(item => item.value);
}

function initFacet(id) {
  const input = el(id);
  const facet = input.closest(".facet");
  const panel = node("div", undefined, "facet-popup");
  const list = node("ul", undefined, "suggestions");
  const hide = node("button", undefined, "link hide-entity");
  hide.type = "button";
  let matches = [];
  let selected = -1;
  list.id = id + "-suggestions";
  list.setAttribute("role", "listbox");
  input.after(panel);
  panel.append(list);
  if (id in hiddenFacets) panel.append(hide);
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", list.id);

  function close() {
    panel.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function focusOption(index, scroll = true) {
    selected = index;
    Array.from(list.children).forEach((option, i) => {
      option.setAttribute("aria-selected", String(i === index));
    });
    const option = list.children[index];
    input.setAttribute("aria-activedescendant", option.id);
    if (scroll) option.scrollIntoView({block: "nearest"});
    updateHideLabel();
  }

  function updateHideLabel() {
    const target = matches[selected < 0 ? 0 : selected];
    hide.textContent = target ? "Убрать «" + target + "» из подсказок" : "";
  }

  hide.addEventListener("click", async () => {
    const target = matches[selected < 0 ? 0 : selected];
    if (!target) return;
    hide.disabled = true;
    try {
      const changed = await updateEntityVisibility(id, target, true);
      if (changed && folded(input.value) === folded(target)) input.value = "";
      input.focus();
      render();
    } finally {
      hide.disabled = false;
    }
  });

  function apply(value) {
    input.value = value;
    input.setCustomValidity("");
    close();
  }

  function render() {
    selected = -1;
    input.removeAttribute("aria-activedescendant");
    matches = suggestions(id, input.value);
    list.replaceChildren(...matches.map((value, i) => {
      const option = node("li", value);
      option.id = list.id + "-" + i;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.addEventListener("mouseenter", () => focusOption(i, false));
      option.addEventListener("mousedown", event => event.preventDefault());
      option.addEventListener("click", () => apply(value));
      return option;
    }));
    panel.hidden = !matches.length;
    input.setAttribute("aria-expanded", String(!panel.hidden));
    updateHideLabel();
  }

  input.addEventListener("focus", render);
  input.addEventListener("click", () => { if (panel.hidden) render(); });
  facet.addEventListener("focusout", event => { if (!facet.contains(event.relatedTarget)) close(); });
  input.addEventListener("input", () => {
    input.setCustomValidity("");
    render();
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) {
      event.preventDefault();
      close();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (panel.hidden) render();
      if (panel.hidden) return;
      event.preventDefault();
      const next = event.key === "ArrowDown" ? selected + 1 : selected < 0 ? matches.length - 1 : selected - 1;
      focusOption((next + matches.length) % matches.length);
    } else if (event.key === "Enter" && !panel.hidden && selected >= 0) {
      event.preventDefault();
      apply(matches[selected]);
    }
  });
  close();
  return {close, render};
}

for (const id of Object.keys(facetValues)) facetMenus[id] = initFacet(id);

for (const id of ["query", ...filterNames, "key"]) {
  const field = el(id);
  const wrapper = node("div", undefined, "field-wrap");
  const button = node("button", "×", "link clear-field");
  button.type = "button";
  const label = field.labels[0]?.textContent.trim() || "поле";
  button.setAttribute("aria-label", "Очистить: " + label);
  button.title = "Очистить";
  if (!field.placeholder) field.placeholder = " ";
  field.replaceWith(wrapper);
  wrapper.append(field, button);
  button.addEventListener("click", () => {
    field.value = "";
    field.setCustomValidity("");
    field.focus();
    field.dispatchEvent(new Event("input", {bubbles: true}));
  });
}

async function refreshFacets() {
  applyFacetData(await request("/facets"));
}

function applyFacetData(data) {
  for (const [id, name] of [["doc_type", "types"], ["person", "persons"], ["place", "places"]]) {
    facetValues[id] = data[name];
    if (id in hiddenFacets) hiddenFacets[id] = data.hidden?.[name] || [];
    if (document.activeElement === el(id)) facetMenus[id].render();
  }
  const entries = Object.entries(hiddenFacets).flatMap(([kind, values]) => values.map(value => {
    const item = node("li");
    const button = node("button", "Вернуть «" + value + "»", "link");
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await updateEntityVisibility(kind, value, false); }
      finally { button.disabled = false; }
    });
    item.append(button);
    return item;
  }));
  el("hidden-entities-list").replaceChildren(...entries);
  el("hidden-entities").hidden = !entries.length;
}

async function updateEntityVisibility(kind, value, hidden) {
  const status = el("facet-status");
  try {
    const data = await request("/facets/entities", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({kind, value, hidden})});
    applyFacetData(data);
    status.textContent = hidden ? "Убрано из подсказок: " + value : "Возвращено в подсказки: " + value;
    return true;
  } catch (error) {
    status.textContent = error.message;
    return false;
  }
}

function setModelOptions(models, selected = "") {
  const field = el("gigachat-model");
  field.replaceChildren(new Option("Автоматически", ""), ...models.map(name => new Option(name, name)));
  if (models.includes(selected)) field.value = selected;
}

function resetModelLoading() {
  modelsRequest?.abort();
  el("load-models").disabled = false;
  el("models-status").textContent = "";
}

function openSettings() {
  el("key").value = key;
  setModelOptions(savedModels, model);
  resetModelLoading();
  el("settings").showModal();
  el("key").focus();
}
el("settings-open").addEventListener("click", openSettings);
el("key-form").addEventListener("submit", () => {
  key = el("key").value.trim();
  model = key ? el("gigachat-model").value : "";
  savedModels = key ? Array.from(el("gigachat-model").options).slice(1).map(option => option.value) : [];
  if (!key) el("rag").checked = false;
});
el("key").addEventListener("input", () => {
  resetModelLoading();
  const isSavedKey = el("key").value.trim() === key;
  setModelOptions(isSavedKey ? savedModels : [], isSavedKey ? model : "");
});
el("load-models").addEventListener("click", async () => {
  const draftKey = el("key").value.trim();
  const status = el("models-status");
  if (!draftKey) {
    status.textContent = "Сначала введите ключ авторизации.";
    return;
  }
  const controller = new AbortController();
  modelsRequest = controller;
  el("load-models").disabled = true;
  status.textContent = "Загружаем список…";
  try {
    const data = await request("/gigachat/models", {method: "POST",
      headers: {"X-GigaChat-Key": draftKey}, signal: controller.signal});
    if (controller.signal.aborted) return;
    setModelOptions(data.models, el("gigachat-model").value);
    status.textContent = data.models.length ? "" : "Для этого ключа нет моделей генерации.";
  } catch (error) {
    if (!controller.signal.aborted) status.textContent = error.message;
  } finally {
    if (!controller.signal.aborted) el("load-models").disabled = false;
  }
});
el("cancel-settings").addEventListener("click", () => el("settings").close());
el("settings").addEventListener("close", () => {
  resetModelLoading();
  el("key").value = "";
  if (!key) el("rag").checked = false;
});
el("rag").addEventListener("change", () => {
  if (el("rag").checked && !key) openSettings();
  if (!el("rag").checked) el("answer").hidden = true;
});

for (const example of document.querySelectorAll(".example")) {
  example.addEventListener("click", () => {
    el("query").value = example.textContent;
    el("search-form").requestSubmit();
  });
}
el("reset").addEventListener("click", () => {
  for (const name of filterNames) {
    el(name).value = "";
    el(name).setCustomValidity("");
    facetMenus[name]?.close();
  }
  if (el("query").value.trim()) el("search-form").requestSubmit();
});

el("search-form").addEventListener("submit", async event => {
  event.preventDefault();
  const id = ++sequence;
  if (current) current.abort();
  current = new AbortController();
  const filters = {};
  for (const name of filterNames) {
    const input = el(name);
    const value = input.value.trim();
    if (!value) continue;
    if (!(name in facetValues)) {
      filters[name] = Number(value);
      continue;
    }
    const exact = facetValues[name].concat(hiddenFacets[name] || [])
      .find(option => folded(option) === folded(value));
    const matches = exact ? [exact] : suggestions(name, value);
    if (matches.length !== 1) {
      input.setCustomValidity("Выберите значение из подсказок или очистите поле.");
      input.reportValidity();
      return;
    }
    filters[name] = input.value = matches[0];
    facetMenus[name].close();
  }
  const options = {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({query: el("query").value, top_k: 10, filters,
      mode: document.querySelector('input[name="search-mode"]:checked').value}), signal: current.signal};
  el("status").textContent = "Идёт поиск…";
  el("cards").replaceChildren();
  el("answer").hidden = true;
  try {
    const data = await request("/search/reading", options);
    if (id !== sequence) return;
    el("cards").replaceChildren(...data.results.map(renderCard));
    el("status").textContent = data.results.length
      ? "Показано документов: " + data.results.length + ". В пределах фильтров: " + data.total_found + "."
      : "Документы не найдены. Проверьте фильтры или добавьте источник.";
    if (!el("rag").checked || !key || !data.results.length) return;
    el("answer").hidden = false;
    el("answer-body").textContent = "GigaChat читает найденные фрагменты…";
    try {
      const reply = await request("/ask", {...options,
        headers: {...options.headers, "X-GigaChat-Key": key, "X-GigaChat-Model": model}});
      if (id !== sequence) return;
      const content = el("answer-body");
      content.replaceChildren(...answerBlocks(reply.answer));
      if (reply.model) content.append(node("p", reply.model, "meta"));
      for (const src of reply.sources) {
        const detail = node("details");
        detail.append(node("summary", "[" + src.number + "] " + src.title),
          node("p", src.source, "meta"), node("blockquote", src.excerpt));
        content.append(detail);
      }
    } catch (error) {
      if (id === sequence) el("answer-body").textContent = error.message;
    }
  } catch (error) {
    if (id === sequence) el("status").textContent = error.message;
  }
});

function selectedSources() {
  return Array.from(el("documents-list").querySelectorAll("input:checked"), input => input.value);
}

function sourceTopicBlock(digest) {
  const block = node("div", undefined, "topic-block");
  const button = node("button", "Темы документа", "link");
  button.type = "button";
  const status = node("p", undefined, "meta");
  status.setAttribute("role", "status");
  block.append(button, status);
  async function load() {
    button.disabled = true;
    status.textContent = "Анализируем фрагменты…";
    if (!topicRequests.has(digest)) {
      topicRequests.set(digest, request("/sources/" + encodeURIComponent(digest) + "/topics"));
    }
    try {
      const {topics, sampled_chunks: sampled, method} = await topicRequests.get(digest);
      if (!topics.length) {
        status.textContent = "В тексте мало материала для выделения тем.";
        return;
      }
      button.hidden = true;
      status.textContent = method === "lda" ? "Тем найдено: " + topics.length + " · LDA"
        : "Краткий текст · один характерный фрагмент";
      const preview = node("p", topics[0].sentence, "topic-preview");
      block.append(preview);
      const details = node("details");
      const list = node("ol", undefined, "topic-results");
      for (const topic of topics) {
        const row = node("li");
        row.append(node("p", topic.sentence), node("p", topic.words.join(", "), "meta"));
        list.append(row);
      }
      details.append(node("summary", "Показать все темы"), list,
        node("p", "Выборка: " + sampled + " фрагм. Формулировки взяты из текста источника.", "meta"));
      block.append(details);
    } catch (error) {
      topicRequests.delete(digest);
      status.textContent = error.message;
      button.disabled = false;
    }
  }
  button.addEventListener("click", load);
  if (topicRequests.has(digest)) load();
  return block;
}

async function refreshSources() {
  const form = el("documents-form");
  form.hidden = true;
  el("documents-status").textContent = "Загружаем список…";
  try {
    const sources = await request("/sources");
    el("documents-list").replaceChildren(...sources.map(source => {
      const item = node("li");
      const label = node("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = source.digest;
      label.append(checkbox, node("span", source.name.replaceAll("_", " ")));
      item.append(label, node("p", "Дел: " + source.documents + " · Фрагментов: " + source.chunks, "meta"),
        sourceTopicBlock(source.digest));
      return item;
    }));
    el("delete-documents").disabled = true;
    form.hidden = !sources.length;
    el("documents-status").textContent = sources.length ? "" : "В коллекции пока нет файлов.";
  } catch (error) {
    el("documents-status").textContent = error.message;
  }
}

function showSection() {
  const hash = window.location.hash;
  const documents = hash === "#documents" || hash === "#upload";
  el("catalog").hidden = el("results").hidden = documents;
  el("documents").hidden = !documents;
  for (const id of ["open-search", "open-documents"]) el(id).removeAttribute("aria-current");
  el(documents ? "open-documents" : "open-search").setAttribute("aria-current", "page");
  if (documents) refreshSources();
}

window.addEventListener("hashchange", showSection);
showSection();
el("documents-list").addEventListener("change", () => {
  el("delete-documents").disabled = !selectedSources().length;
});
el("documents-form").addEventListener("submit", async event => {
  event.preventDefault();
  const digests = selectedSources();
  if (!digests.length) return;
  const message = "Удалить выбранные файлы из коллекции (" + digests.length +
    ")? Из базы будут удалены все их дела и фрагменты.";
  if (!window.confirm(message)) return;
  el("delete-documents").disabled = true;
  try {
    const result = await request("/sources", {method: "DELETE", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({digests})});
    for (const digest of digests) topicRequests.delete(digest);
    ++sequence;
    current?.abort();
    el("cards").replaceChildren();
    el("answer").hidden = true;
    el("status").textContent = "Коллекция обновилась. Чтобы получить новую выдачу, нажмите «Найти».";
    await refreshSources();
    el("documents-status").textContent = "Удалено файлов: " + result.deleted + ".";
    try { await refreshFacets(); }
    catch { el("documents-status").textContent += " Для обновления фильтров перезагрузите страницу."; }
    for (const id of Object.keys(facetValues)) {
      if (el(id).value && !facetValues[id].includes(el(id).value)) {
        el(id).value = "";
        el(id).setCustomValidity("");
      }
    }
  } catch (error) {
    el("documents-status").textContent = error.message;
    el("delete-documents").disabled = !selectedSources().length;
  }
});
function showUpload(entry, text, done, total) {
  entry.status.textContent = text;
  entry.progress.hidden = !(total || done === undefined);
  if (entry.progress.hidden) return;
  if (total) {
    entry.progress.max = total;
    entry.progress.value = done;
  } else {
    entry.progress.removeAttribute("value");
  }
}

async function uploadOne(entry) {
  if (entry.file.size > 16 * 1024 * 1024) throw new Error("Максимальный размер файла — 16 МиБ.");
  const form = new FormData();
  form.append("file", entry.file);
  showUpload(entry, "Передаём файл…");
  const {job} = await request("/upload/jobs", {method: "POST", body: form});
  const stages = {queued: "Ожидает обработки…", parsing: "Читаем и нормализуем текст…",
    duplicates: "Проверяем совпадение с коллекцией…", indexing: "Распознаём сущности и строим эмбеддинги",
    saving: "Сохраняем индекс…"};
  while (true) {
    const state = await request("/upload/jobs/" + encodeURIComponent(job), {cache: "no-store"});
    if (state.stage === "error") throw new Error(state.message);
    if (state.stage === "done") {
      const {documents, chunks} = state.result;
      showUpload(entry, "Добавлен · Дел: " + documents + " · Фрагментов: " + chunks, 1, 0);
      return;
    }
    const counts = state.total ? " · " + state.done + " из " + state.total : "";
    showUpload(entry, stages[state.stage] + counts, state.total ? state.done : undefined, state.total);
    await new Promise(resolve => setTimeout(resolve, 650));
  }
}

async function processUploads() {
  if (uploading) return;
  uploading = true;
  try {
    while (uploadQueue.length) {
      const entry = uploadQueue.shift();
      el("upload-status").textContent = "Файлов в ожидании: " + uploadQueue.length + ".";
      try {
        await uploadOne(entry);
      } catch (error) {
        entry.status.classList.add("upload-error");
        showUpload(entry, error.message, 0, 0);
        continue;
      }
      await refreshSources();
      try { await refreshFacets(); }
      catch { entry.status.textContent += " · Для обновления фильтров перезагрузите страницу."; }
    }
  } finally {
    el("upload-status").textContent = "Обработка очереди завершена.";
    uploading = false;
  }
}

el("upload-form").addEventListener("submit", event => {
  event.preventDefault();
  const queue = el("upload-queue");
  if (!uploading) queue.replaceChildren();
  queue.hidden = false;
  for (const file of el("file").files) {
    const item = node("li");
    const status = node("div", "В очереди", "meta");
    const progress = document.createElement("progress");
    progress.setAttribute("aria-label", "Обработка " + file.name);
    progress.hidden = true;
    item.append(node("strong", file.name), progress, status);
    queue.append(item);
    uploadQueue.push({file, status, progress});
  }
  el("file").value = "";
  processUploads();
});

refreshFacets().catch(error => { if (!sequence) el("status").textContent = error.message; });
