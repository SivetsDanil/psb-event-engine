"use strict";
// Админка: список триггеров новостей и добавление нового триггера-колонки.

function showResult(content, error = false) {
  const box = el("p", "result" + (error ? " error" : ""));
  box.append(content);
  $("trigger-result").replaceChildren(box);
}

let listRequest = 0;
async function loadTriggers() {
  const request = ++listRequest;
  try {
    const data = await getJSON("/api/admin/triggers");
    if (request !== listRequest) return;
    $("trigger-rows").replaceChildren(...data.triggers.map((trigger) => {
      const row = el("tr");
      row.insertCell().append(el("span", "mono", trigger.code));
      const title = row.insertCell();
      title.textContent = trigger.title;
      if (trigger.action) title.append(el("span", "sub", "→ " + trigger.action));
      row.insertCell().append(signalChip({kind: trigger.kind, title: trigger.kind === "risk" ? "риск" : "продажи",
                                          score: trigger.default_score}));
      row.insertCell().textContent = trigger.keywords.join(", ") || "только готовые оценки";
      const filled = row.insertCell();
      filled.className = "r";
      filled.textContent = intFormat.format(trigger.filled) + " из " + intFormat.format(trigger.rows);
      const progress = Number.isInteger(trigger.collected_articles) && Number.isInteger(trigger.processed_articles)
        ? "Публикаций по ключевым словам категории — " + intFormat.format(trigger.collected_articles)
          + ". Из них обработано моделью — " + intFormat.format(trigger.processed_articles) + "."
        : "Статистика обработки публикаций временно недоступна.";
      filled.title = progress + " Счётчик показывает число компаний с подтверждённой оценкой по категории, включая нулевую.";
      filled.setAttribute("aria-description", filled.title);
      return row;
    }));
    const marks = data.feedback;
    const count = $("feedback-count");
    count.replaceChildren("Отметок менеджеров: " + intFormat.format(marks) + (marks ? " · " : ""));
    if (marks) {
      const link = el("a", "", "скачать CSV");
      link.href = "/api/admin/feedback.csv";
      count.append(link);
    }
  } catch (error) {
    if (request === listRequest) showResult("Не удалось загрузить триггеры: " + error.message, true);
  }
}

$("trigger-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter || event.target.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const {trigger} = await postJSON("/api/admin/triggers", {
      code: $("trigger-code").value.trim(), title: $("trigger-title").value.trim(), kind: $("trigger-kind").value,
      action: $("trigger-action").value.trim(), keywords: $("trigger-keywords").value});
    const text = el("span");
    text.append("Добавлена колонка ", el("code", "", trigger.code), ": у " + intFormat.format(trigger.rows_with_null) +
                " компаний в ней NULL.");
    showResult(text);
    event.target.reset();
    await loadTriggers();
  } catch (error) {
    showResult(error.message, true);
  } finally {
    button.disabled = false;
  }
});
loadTriggers();
function refreshVisible() {
  if (!document.hidden) loadTriggers();
}
document.addEventListener("visibilitychange", refreshVisible);
window.setInterval(refreshVisible, 30000);
