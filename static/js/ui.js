/* Ненавязчивые иконки для навигации, заголовков и действий. */
(function () {
  const NS = "http://www.w3.org/2000/svg";

  function makeIcon(name) {
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "ui-icon");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    const use = document.createElementNS(NS, "use");
    use.setAttribute("href", "#i-" + name);
    svg.appendChild(use);
    return svg;
  }

  const sectionIcons = {
    dashboard: "home",
    buildings: "building",
    premises: "layout",
    contracts: "file-text",
    tenants: "users",
    equipment: "package",
    services: "zap",
    meters: "gauge",
    readings: "clipboard",
    charges: "calculator",
    accruals: "receipt",
    payments: "wallet",
    receivables: "arrow-down-circle",
    payables: "arrow-up-circle",
    taxes: "landmark",
    documents: "folder",
    reports: "bar-chart",
    landlords: "sliders",
    team: "user-check",
    profile: "user-check"
  };

  function iconFromPath(path) {
    if (path === "/" || path === "" || path === "/manage/") return "home";
    if (path === "/profile/") return "user-check";
    const manageSections = [
      ["/manage/buildings/", "building"],
      ["/manage/premises/", "layout"],
      ["/manage/contracts/", "file-text"],
      ["/manage/tenants/", "users"],
      ["/manage/equipment/", "package"],
      ["/manage/services/", "zap"],
      ["/manage/meters/", "gauge"],
      ["/manage/readings/", "clipboard"],
      ["/manage/building-charges/", "calculator"],
      ["/manage/accruals/", "receipt"],
      ["/manage/payments/", "wallet"],
      ["/manage/receivables/", "arrow-down-circle"],
      ["/manage/payables/", "arrow-up-circle"],
      ["/manage/taxes/", "landmark"],
      ["/manage/documents/", "folder"],
      ["/manage/reports/", "bar-chart"],
      ["/manage/landlords/", "sliders"],
      ["/manage/team/", "user-check"]
    ];
    for (let j = 0; j < manageSections.length; j += 1) {
      if (path.indexOf(manageSections[j][0]) === 0) return manageSections[j][1];
    }
    if (path.indexOf("/contracts/") === 0) return "file-text";
    if (path.indexOf("/accruals/") === 0) return "receipt";
    if (path.indexOf("/readings/") === 0) return "clipboard";
    if (path.indexOf("/documents/") === 0) return "folder";
    if (path.indexOf("/max/") === 0) return "message-circle";
    if (path.indexOf("/notifications/") === 0) return "bell";
    if (path.indexOf("/team/") === 0) return "users";
    if (path.indexOf("/login/") === 0) return "log-in";
    return "";
  }

  const buttonRules = [
    [/^(нов(ый|ая|ое|ые|ого|ую|ым)|добавить|создать)/i, "plus"],
    [/^изменить|^редактировать/i, "pencil"],
    [/^удалить/i, "trash-2"],
    [/архив/i, "archive"],
    [/^(восстановить|вернуть)/i, "rotate-ccw"],
    [/^сохранить/i, "save"],
    [/^(отмена|отменить)/i, "x"],
    [/^назад/i, "arrow-left"],
    [/^(выйти|выход)/i, "log-out"],
    [/^(войти|вход)/i, "log-in"],
    [/^(показать|фильтр)/i, "filter"],
    [/^сбросить/i, "rotate-ccw"],
    [/^(скачать|экспорт|csv)/i, "download"],
    [/^печать/i, "printer"],
    [/^(далее|продолжить)/i, "arrow-right"],
    [/заполнить по инн/i, "search"],
    [/^заполнить по бик/i, "search"],
    [/^отправить/i, "send"],
    [/тарифы/i, "percent"],
    [/^(оплатить|отметить)/i, "check-circle"]
  ];

  function iconForButton(text) {
    const normalized = text.replace(/\s+/g, " ").trim();
    for (let i = 0; i < buttonRules.length; i += 1) {
      if (buttonRules[i][0].test(normalized)) return buttonRules[i][1];
    }
    return "";
  }

  function decoratePageHeading() {
    const heading = document.querySelector(".page-head h1");
    if (!heading || heading.querySelector(".ui-icon")) return;
    const section = document.body.getAttribute("data-section") || "";
    const icon = sectionIcons[section] || iconFromPath(window.location.pathname);
    if (icon) heading.insertBefore(makeIcon(icon), heading.firstChild);
  }

  function decorateButtons() {
    document.querySelectorAll(".btn, .sidebar-logout").forEach(function (element) {
      if (element.querySelector(".ui-icon")) return;
      const icon = iconForButton(element.textContent || "");
      if (!icon) return;
      element.insertBefore(makeIcon(icon), element.firstChild);
    });
  }

  function init() {
    decoratePageHeading();
    decorateButtons();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
