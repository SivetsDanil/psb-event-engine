"use strict";

const query = new URLSearchParams(location.search);
const source = query.get("source") || "registry";
const segment = query.get("segment") || "potential";
const registry = source === "registry";
const percentValue = value => value.toLocaleString("ru-RU", {maximumFractionDigits: 2}) + "\u00A0%";
const years = new Intl.NumberFormat("ru-RU", {style: "unit", unit: "year", unitDisplay: "long"});
const factorPoints = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 3, signDisplay: "exceptZero"});

function newsLink(title, url) {
  try {
    const parsed = new URL(url);
    if (["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password) {
      const link = el("a", "company-link", title);
      link.href = parsed.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    }
  } catch {
    // У публикации может отсутствовать корректный адрес.
  }
  return el("span", "", title);
}

function companyParams() {
  const params = new URLSearchParams(query);
  params.set("source", source);
  params.set("segment", segment);
  return params;
}

function portfolioParams() {
  const params = new URLSearchParams({source, segment});
  if (registry && query.get("product")) params.set("product", query.get("product"));
  return params;
}
