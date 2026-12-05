"use strict";
// Админка: список триггеров новостей и добавление нового триггера-колонки.

function showResult(content, error = false) {
  const box = el("p", "result" + (error ? " error" : ""));
  box.append(content);
  $("trigger-result").replaceChildren(box);
}

const KEYWORDS_SHOWN = 5;
const plural = (n, one, few, many) => {
  const tail = n % 100, last = n % 10;
  if (tail > 10 && tail < 20) return many;
  return last === 1 ? one : last >= 2 && last <= 4 ? few : many;
};

function stat(value, label, detail) {
  // Плитка сводки: крупное число, подпись и необязательная строка пояснения.
  const tile = el("div", "trigger-stat" + (value === 0 ? " zero" : ""));
  tile.append(el("strong", "", intFormat.format(value)), el("span", "", label));
  if (detail) tile.append(detail);
  return tile;
}

function flowStep(value, label) {
  const step = el("span", "flow-step" + (value ? "" : " zero"));
  step.append(el("b", "", intFormat.format(value)), " " + label);
  return step;
}

function triggerCard(trigger) {
  const card = el("article", "trigger-card is-" + trigger.kind);
  const head = el("div", "trigger-head");
  head.append(el("span", "kind is-" + trigger.kind, trigger.kind === "risk" ? "Риск" : "Продажи"),
              el("span", "mono trigger-code", trigger.code));
  card.append(head, el("h3", "", trigger.title));
  if (trigger.description) card.append(el("p", "trigger-desc", trigger.description));
  if (trigger.action) {
    const action = el("p", "trigger-action");
    action.append(el("span", "", trigger.kind === "risk" ? "Что сделать" : "Что предложить"), trigger.action);
    card.append(action);
  }
  const words = el("div", "keywords");
  if (trigger.keywords.length) {
    trigger.keywords.slice(0, KEYWORDS_SHOWN).forEach((word) => words.append(el("span", "kw", word)));
    const rest = trigger.keywords.length - KEYWORDS_SHOWN;
    if (rest > 0) {
      const more = el("span", "kw more", "+" + rest);
      more.title = trigger.keywords.slice(KEYWORDS_SHOWN).join(", ");
      words.append(more);
    }
  } else {
    words.append(el("span", "kw empty", "только готовые оценки"));
  }
  card.append(words);
  const flow = el("div", "trigger-flow");
  const known = Number.isInteger(trigger.collected_articles) && Number.isInteger(trigger.processed_articles);
  if (known && trigger.collected_articles) {
    flow.append(flowStep(trigger.collected_articles, plural(trigger.collected_articles, "публикация", "публикации", "публикаций")),
                el("i", "", "→"), flowStep(trigger.processed_articles, "разобрано"),
                el("i", "", "→"), flowStep(trigger.filled, plural(trigger.filled, "компания", "компании", "компаний")));
  } else {
    flow.append(el("span", "flow-step zero", known ? "Публикаций по этой теме пока нет" : "Статистика обработки временно недоступна"));
  }
  flow.title = "Публикации найдены по ключевым словам, разобраны моделью; компании — с подтверждённой оценкой, включая нулевую.";
  card.append(flow);
  return card;
}

function showSummary(data) {
  const triggers = data.triggers;
  const sum = (key) => triggers.reduce((total, t) => total + (Number.isInteger(t[key]) ? t[key] : 0), 0);
  const sales = triggers.filter((t) => t.kind !== "risk").length;
  const rows = triggers[0]?.rows || 0;
  const marks = data.feedback;
  const csv = el("span", "stat-note");
  if (marks) {
    const link = el("a", "", "скачать CSV");
    link.href = "/api/admin/feedback.csv";
    csv.append(link);
  } else {
    csv.textContent = "пока нет";
  }
  $("trigger-summary").replaceChildren(
    stat(triggers.length, plural(triggers.length, "триггер", "триггера", "триггеров"),
         el("span", "stat-note", "продажи — " + sales + " · риск — " + (triggers.length - sales))),
    stat(sum("collected_articles"), "публикаций найдено", el("span", "stat-note", "разобрано моделью — " + intFormat.format(sum("processed_articles")))),
    stat(sum("filled"), "компаний с оценкой", el("span", "stat-note", "из " + intFormat.format(rows) + " в реестре")),
    stat(marks, "отметок менеджеров", csv));
  $("sales-count").textContent = String(sales);
  $("risk-count").textContent = String(triggers.length - sales);
}

let listRequest = 0;
async function loadTriggers() {
  const request = ++listRequest;
  try {
    const data = await getJSON("/api/admin/triggers");
    if (request !== listRequest) return;
    showSummary(data);
    knownCodes = new Set(data.triggers.map((t) => t.code));
    updateForm();
    $("sales-rows").replaceChildren(...data.triggers.filter((t) => t.kind !== "risk").map(triggerCard));
    $("risk-rows").replaceChildren(...data.triggers.filter((t) => t.kind === "risk").map(triggerCard));
  } catch (error) {
    if (request === listRequest) showResult("Не удалось загрузить триггеры: " + error.message, true);
  }
}

// ---------- новый триггер: одно поле, остальное выводится и видно на карточке-превью ----------
const TRANSLIT = {а: "a", б: "b", в: "v", г: "g", д: "d", е: "e", ж: "zh", з: "z", и: "i", й: "y", к: "k", л: "l",
  м: "m", н: "n", о: "o", п: "p", р: "r", с: "s", т: "t", у: "u", ф: "f", х: "kh", ц: "ts", ч: "ch", ш: "sh",
  щ: "sch", ъ: "", ы: "y", ь: "", э: "e", ю: "yu", я: "ya"};
const ENDINGS = ["иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими", "иях", "ией", "ия", "ие", "ий", "ый",
  "ой", "ая", "яя", "ое", "ее", "ые", "ов", "ев", "ам", "ям", "ах", "ях", "ом", "ем", "а", "я", "ы", "и", "е", "у",
  "ю", "о", "ь", "й"];
// Слова, по которым событие скорее говорит о риске, чем о поводе для продажи. Тип можно переключить вручную.
const RISK_WORDS = /^(долг|задолж|взыск|банкрот|ликвид|штраф|недоимк|проверк|блокир|арест|просроч|убыт|сокращ|увольн|отзыв|лишен|санкц|претенз|расторж|приостанов|авари|пожар|забастов|уголовн|обыск|мошенн|неплат|дефолт|судебн)|^(иск|суд|спор)(а|ы|и|у|ом|ов|ам|ами|ах|е)?$/;
const RESERVED_CODES = new Set(["inn", "updated_at", "rowid", "oid", "_rowid_"]);
const DEFAULT_ACTION = {sales: "Связаться с клиентом и предложить продукт под событие",
                        risk: "Проверить клиента и обновить оценку риска"};
const MODE_TEXT = {
  title: {label: "Как называется событие", placeholder: "Открытие филиала",
          help: "Код колонки, ключевые слова и тип появятся сами — проверьте их на карточке-превью."},
  keywords: {label: "Ключевые слова через запятую", placeholder: "новый филиал, открыл офис, расширени",
             help: "Можно часть слова: по ним новость без готовой оценки получает +1 или −1. Название и код появятся сами."},
};
const EXAMPLE = {code: "otkrytie_filiala", title: "Открытие филиала", kind: "sales", keywords: ["открытие филиал"],
                 action: DEFAULT_ACTION.sales};
let knownCodes = new Set();
let kindTouched = false;

const norm = (text) => text.toLocaleLowerCase("ru").replace(/ё/g, "е").replace(/\s+/g, " ").trim();
const checked = (name) => document.querySelector(`input[name="${name}"]:checked`).value;

function stem(word) {
  // Грубое отсечение окончания: «филиала» → «филиал», чтобы ключ ловил разные падежи.
  for (const ending of ENDINGS) {
    if (word.endsWith(ending) && word.length - ending.length >= 4) return word.slice(0, -ending.length);
  }
  return word;
}

function toCode(text) {
  let code = norm(text).replace(/[а-я]/g, (letter) => TRANSLIT[letter] ?? "")
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 34).replace(/_+$/, "");
  if (!/^[a-z]/.test(code)) code = "t_" + code;
  if (code.length < 2) code = "trigger";
  let unique = code;
  for (let n = 2; knownCodes.has(unique) || RESERVED_CODES.has(unique); n++) unique = code + "_" + n;
  return unique;
}

function draft() {
  const mode = checked("tf-mode");
  const source = $("trigger-source").value.trim();
  let title, keywords;
  if (mode === "title") {
    title = source.replace(/\s+/g, " ").slice(0, 120);
    const words = norm(source).split(" ").filter(Boolean);
    keywords = words.length ? [[...words.slice(0, -1), stem(words.at(-1))].join(" ")] : [];
  } else {
    keywords = [...new Set(source.split(/[,;\n]/).map(norm).filter(Boolean))];
    const first = keywords[0] || "";
    title = $("trigger-title").value.trim() || (first && first[0].toLocaleUpperCase("ru") + first.slice(1));
  }
  const words = norm([title, ...keywords].join(" ")).split(/[^а-яa-z0-9]+/);
  const autoKind = words.some((word) => RISK_WORDS.test(word)) ? "risk" : "sales";
  if (!kindTouched) document.querySelector(`input[name="tf-kind"][value="${autoKind}"]`).checked = true;
  const kind = checked("tf-kind");
  const code = $("trigger-code").value.trim().toLowerCase() || toCode(title || keywords[0] || "");
  const action = $("trigger-action").value.trim() || DEFAULT_ACTION[kind];
  return {mode, source, title, keywords, kind, code, action};
}

function updateForm() {
  const mode = checked("tf-mode");
  const text = MODE_TEXT[mode];
  $("tf-label").textContent = text.label;
  $("trigger-source").placeholder = text.placeholder;
  $("tf-help").textContent = text.help;
  $("tf-title-field").hidden = mode !== "keywords";
  const current = draft();
  const empty = !current.source;
  // Подсказки в «Уточнить детали» показывают выведенные значения: пустое поле — значит, берётся подсказка.
  $("trigger-code").placeholder = empty ? EXAMPLE.code : toCode(current.title || current.keywords[0] || "");
  $("trigger-action").placeholder = DEFAULT_ACTION[current.kind];
  $("trigger-title").placeholder = current.keywords[0] ? current.title : "Новый филиал";
  $("tf-kind-note").textContent = kindTouched ? "выбран вручную" : "определяется по словам";
  const card = triggerCard({...(empty ? EXAMPLE : current), description: "",
                            collected_articles: 0, processed_articles: 0, filled: 0});
  card.classList.toggle("is-ghost", empty);
  $("trigger-preview").replaceChildren(card);
}

$("trigger-form").addEventListener("input", (event) => {
  if (event.target.name === "tf-kind") kindTouched = true;
  updateForm();
});
$("trigger-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const current = draft();
  if (!current.source) {
    showResult(current.mode === "title" ? "Введите название события." : "Введите хотя бы одно ключевое слово.", true);
    $("trigger-source").focus();
    return;
  }
  const button = event.submitter || event.target.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const {trigger} = await postJSON("/api/admin/triggers", {
      code: current.code, title: current.title, kind: current.kind, action: current.action, keywords: current.keywords});
    const text = el("span");
    text.append("Добавлен триггер «" + trigger.title + "» — колонка ", el("code", "", trigger.code),
                ", у " + intFormat.format(trigger.rows_with_null) + " компаний в ней пока NULL.");
    showResult(text);
    event.target.reset();
    kindTouched = false;
    await loadTriggers();
  } catch (error) {
    showResult(error.message, true);
  } finally {
    button.disabled = false;
  }
});
updateForm();
loadTriggers();
function refreshVisible() {
  if (!document.hidden) loadTriggers();
}
document.addEventListener("visibilitychange", refreshVisible);
window.setInterval(refreshVisible, 30000);
