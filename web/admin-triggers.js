"use strict";
// Админка: список триггеров новостей и добавление нового триггера-колонки.

function showResult(content, error = false) {
  const box = el("p", "result" + (error ? " error" : ""));
  box.append(content);
  $("trigger-result").replaceChildren(box);
}

async function loadTriggers() {
  try {
    const data = await getJSON("/api/admin/triggers");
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
    showResult("Не удалось загрузить триггеры: " + error.message, true);
  }
}

$("trigger-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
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
    loadTriggers();
  } catch (error) {
    showResult(error.message, true);
  } finally {
    button.disabled = false;
  }
});
loadTriggers();
