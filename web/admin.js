"use strict";

const byId = id => document.getElementById(id);
const dateTime = new Intl.DateTimeFormat("ru-RU", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  timeZone: "Europe/Moscow"
});
const integer = new Intl.NumberFormat("ru-RU");
const impactNumber = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 3, signDisplay: "exceptZero"});
const statusText = {
  success: "Завершён", partial: "Завершён с ограничениями", failed: "Ошибка",
  interrupted: "Прерван", running: "Выполняется"
};
const stageText = {collect: "Сбор новостей", parse: "Оценка новостей"};
const endpoint = "/api/admin/news";
let state = null;
let revision = 0;
let changing = false;
let profileDirty = false;
let timer;

function timestamp(value) {
  const instant = value && new Date(value);
  return instant && Number.isFinite(instant.getTime()) ? dateTime.format(instant) + " МСК" : "—";
}

function count(id, value) {
  byId(id).textContent = Number.isSafeInteger(value) && value >= 0 ? integer.format(value) : "—";
}

function showError(message) {
  byId("service-error").textContent = message;
  byId("service-error").hidden = !message;
}

function controls() {
  byId("schedule-enabled").disabled = changing || !state;
  byId("run-now").disabled = changing || !state || state.running;
  byId("run-now").textContent = state?.running ? "Обработка идёт" : "Запустить сейчас";
  byId("save-model").disabled = changing || !state;
  for (const id of ["model-provider", "model-url", "model-id", "model-key"]) {
    byId(id).disabled = changing || !state;
  }
}

function modelFields() {
  const provider = byId("model-provider").value;
  const custom = provider === "openai-compatible" || provider === "ollama";
  byId("model-demo-note").hidden = provider !== "qwen-demo";
  byId("model-address-fields").hidden = !custom;
  byId("model-key-field").hidden = provider !== "openai-compatible";
  byId("model-url").required = byId("model-id").required = custom;
  byId("model-url").placeholder = provider === "ollama" ? "http://localhost:11434" : "https://api.example.org/v1";
}

function readModelForm() {
  const provider = byId("model-provider").value;
  if (provider !== "openai-compatible" && provider !== "ollama") return {provider};
  return {provider, base_url: byId("model-url").value.trim(), model: byId("model-id").value.trim(),
    key_env: provider === "openai-compatible" ? byId("model-key").value.trim() : ""};
}

function latestEstimate(item, error) {
  const hasEstimate = Number.isFinite(item?.impact);
  byId("latest-panel").hidden = !hasEstimate && !error;
  byId("latest-evidence").hidden = !hasEstimate;
  byId("latest-unavailable").textContent = error || "";
  byId("latest-unavailable").hidden = !error;
  if (!hasEstimate) return;
  const heading = byId("latest-headline");
  heading.textContent = item.title;
  let sourceURL;
  try { sourceURL = new URL(item.url); } catch { /* Missing publisher URL. */ }
  if (sourceURL && ["https:", "http:"].includes(sourceURL.protocol)) {
    const link = document.createElement("a");
    link.className = "company-link";
    link.href = sourceURL.href;
    link.rel = "noopener noreferrer";
    link.target = "_blank";
    link.textContent = item.title;
    heading.replaceChildren(link);
  }
  byId("latest-source").textContent = [item.published_at?.split("-").reverse().join("."),
    item.source, item.source_rank && "Ранг доверия " + item.source_rank, item.model].filter(Boolean).join(" · ");
  const impact = byId("latest-impact");
  const direction = item.impact > 0 ? "Положительное" : item.impact < 0 ? "Отрицательное" : "Нейтральное";
  impact.textContent = direction + " влияние · " + impactNumber.format(100 * item.impact) + " по шкале от −100 до +100";
  impact.className = item.impact > 0 ? "up" : item.impact < 0 ? "down" : "flat";
  byId("latest-quote").textContent = item.excerpt || "";
  byId("latest-quote").hidden = !item.excerpt;
  const company = byId("latest-company");
  let companyURL;
  try { if (item.company_url) companyURL = new URL(item.company_url, location.origin); } catch { /* No valid company link. */ }
  company.hidden = !companyURL || companyURL.origin !== location.origin || companyURL.pathname !== "/company";
  if (!company.hidden) {
    company.href = companyURL.href;
    company.textContent = "Открыть карточку компании · ИНН " + item.inn;
  }
}

function render(value) {
  state = value;
  controls();
  byId("schedule-enabled").checked = state.enabled;
  byId("next-run").textContent = state.enabled ? timestamp(state.next_run_at) : "Расписание выключено";
  byId("model-name").textContent = state.model?.model || "Модель не указана";
  byId("model-note").textContent = state.model?.note || "";
  if (!profileDirty) {
    const profile = state.model_profile;
    byId("model-provider").value = profile.provider;
    byId("model-url").value = profile.base_url || "";
    byId("model-id").value = profile.model || "";
    byId("model-key").value = profile.key_env || "";
    modelFields();
  }
  latestEstimate(state.latest_estimate, state.estimate_error);
  const job = state.last_job;
  const status = byId("job-status");
  status.textContent = job?.status === "running" ? stageText[job.stage] || statusText.running :
    statusText[job?.status] || "";
  status.className = job?.status === "success" ? "up" : job?.status === "failed" ? "down" : "flat";
  byId("job-counts").hidden = !job;
  const issue = byId("job-error");
  // Older runs stored the number of failed requests without a separate count of affected sites.
  issue.textContent = (job?.error || "").replace(/^Ошибок загрузки у источников: /, "Неудачных загрузок: ");
  issue.hidden = !job?.error;
  const loadErrors = job?.collection?.errors || [];
  const parseErrors = job?.parsing?.errors || [];
  byId("source-errors").hidden = !loadErrors.length && !parseErrors.length;
  if (!job) {
    byId("job-info").textContent = "Запусков ещё не было.";
    return;
  }
  byId("job-info").textContent = [
    job.trigger === "scheduled" ? "Запуск по расписанию" : "Ручной запуск",
    "Начало " + timestamp(job.started_at),
    job.finished_at && "Окончание " + timestamp(job.finished_at)
  ].filter(Boolean).join(" · ");
  count("discovered", job.collection?.discovered);
  count("collected", job.collection?.articles);
  count("failures", job.collection?.failures);
  count("processed", job.parsing?.processed);
  count("scored", job.parsing?.scored_articles);
  count("estimates", job.parsing?.estimates);
  count("remaining", job.parsing?.remaining);
  if (loadErrors.length || parseErrors.length) {
    byId("source-summary").textContent = "Подробности ошибок запуска";
    const list = byId("source-errors-list");
    const messages = loadErrors.map(entry => [entry.url, entry.message]);
    messages.push(...parseErrors.map(entry => [entry.title || entry.article_id, entry.message]));
    list.replaceChildren(...messages.map(parts => {
      const row = document.createElement("li");
      row.textContent = parts.filter(Boolean).join(" — ");
      return row;
    }));
  }
}

function pollLater() {
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(refresh, state?.running ? 2000 : 15000);
}

async function request(path, payload) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const options = {cache: "no-store", signal: controller.signal};
    if (payload !== undefined) Object.assign(options, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
    });
    const response = await fetch(endpoint + path, options);
    if (!response.ok && response.status !== 409) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "Сервер ответил HTTP " + response.status);
    }
    return {code: response.status, data: await response.json()};
  } finally { clearTimeout(timeout); }
}

async function refresh() {
  if (changing) return;
  const current = ++revision;
  try {
    const result = await request("");
    if (current !== revision) return;
    render(result.data);
    showError("");
  } catch {
    if (current !== revision) return;
    showError("Не удалось обновить состояние. Проверьте, что сервер приложения работает.");
  } finally {
    if (current === revision) pollLater();
  }
}

async function change(path, payload) {
  if (changing) return;
  ++revision;
  clearTimeout(timer);
  changing = true;
  controls();
  showError("");
  byId("action-message").textContent = "";
  try {
    const result = await request(path, payload);
    if (path === "/model") profileDirty = false;
    render(result.data);
    byId("action-message").textContent = result.code === 409 ? "Обработка уже запущена." :
      path === "/run" ? "Запуск принят." :
      path === "/model" ? "Подключение для следующих запусков сохранено." :
        result.data.enabled ? "Автозапуск включён." : "Автозапуск выключен.";
  } catch (error) {
    if (state) byId("schedule-enabled").checked = state.enabled;
    showError(error.message || "Сервер не подтвердил действие.");
  } finally {
    changing = false;
    controls();
    pollLater();
  }
}

byId("model-form").addEventListener("input", () => { profileDirty = true; });
byId("model-url").addEventListener("input", () => { byId("model-key").value = ""; });
byId("model-provider").addEventListener("change", () => {
  profileDirty = true;
  byId("model-key").value = byId("model-url").value = byId("model-id").value = "";
  modelFields();
});
byId("model-form").addEventListener("submit", event => {
  event.preventDefault();
  change("/model", readModelForm());
});
byId("run-now").addEventListener("click", () => change("/run", {}));
byId("schedule-enabled").addEventListener("change", event => change("/schedule", {enabled: event.target.checked}));
document.addEventListener("visibilitychange", () => {
  clearTimeout(timer);
  if (!document.hidden) refresh();
});
refresh();
