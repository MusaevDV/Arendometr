/* Асинхронные подсказки DaData: адрес и банк по БИК. */
(function () {
  const section = document.body.getAttribute("data-section") || "";
  const scopeMap = {
    buildings: "building",
    tenants: "tenant",
    landlords: "landlord",
    payables: "supplier"
  };
  const scope = scopeMap[section];
  if (!scope) return;

  const addressUrl = document.body.getAttribute("data-dadata-address-url") || "";
  const bankUrl = document.body.getAttribute("data-dadata-bank-url") || "";
  const addressInput =
    section === "landlords"
      ? document.getElementById("id_legal_address")
      : (section === "buildings" || section === "tenants")
        ? document.getElementById("id_address")
        : null;

  function setField(name, value) {
    const field = document.getElementById("id_" + name);
    if (!field) return;
    field.value = value == null ? "" : value;
    field.dispatchEvent(new Event("input", {bubbles: true}));
    field.dispatchEvent(new Event("change", {bubbles: true}));
  }

  function makeSuggestionList(input) {
    const list = document.createElement("div");
    list.className = "dadata-suggest-list";
    list.hidden = true;
    input.insertAdjacentElement("afterend", list);
    input.setAttribute("autocomplete", "off");
    return list;
  }

  function setupAddressSuggestions(input) {
    if (!input || !addressUrl || input.closest(".field").querySelector(".dadata-suggest-list")) return;
    const list = makeSuggestionList(input);
    const fiasTarget = document.getElementById("id_fias_id");
    const field = input.closest(".field");
    let timer = null;
    let controller = null;
    let requestId = 0;
    let items = [];
    let active = -1;
    const memo = new Map();

    function hide() {
      list.hidden = true;
      list.textContent = "";
      items = [];
      active = -1;
    }

    function choose(item) {
      input.value = item.unrestricted_value || item.value || "";
      if (fiasTarget && item.fias_id) fiasTarget.value = item.fias_id;
      input.dispatchEvent(new Event("change", {bubbles: true}));
      hide();
      input.focus();
    }

    function render() {
      list.textContent = "";
      list.hidden = false;
      if (!items.length) {
        const empty = document.createElement("div");
        empty.className = "dadata-suggest-empty";
        empty.textContent = "Адрес не найден";
        list.appendChild(empty);
        return;
      }
      items.forEach(function (item, index) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "dadata-suggest-item" + (index === active ? " active" : "");
        const main = document.createElement("span");
        main.className = "dadata-suggest-main";
        main.textContent = item.unrestricted_value || item.value || "";
        const meta = document.createElement("span");
        meta.className = "dadata-suggest-meta";
        meta.textContent = item.postal_code ? "индекс " + item.postal_code : "";
        button.appendChild(main);
        if (meta.textContent) button.appendChild(meta);
        button.addEventListener("mousedown", function (event) {
          event.preventDefault();
          choose(item);
        });
        list.appendChild(button);
      });
    }

    function load(q) {
      if (memo.has(q)) {
        items = memo.get(q);
        active = -1;
        render();
        return;
      }
      if (controller) controller.abort();
      controller = new AbortController();
      const localRequestId = ++requestId;
      list.hidden = false;
      list.textContent = "Ищу адрес…";
      const url = addressUrl + "?q=" + encodeURIComponent(q) + "&scope=" + encodeURIComponent(scope);
      fetch(url, {headers: {"Accept": "application/json"}, signal: controller.signal})
        .then(function (response) { return response.json(); })
        .then(function (data) {
          if (localRequestId !== requestId) return;
          if (!data.ok) {
            list.textContent = data.error || "DaData не ответила.";
            return;
          }
          items = (data.suggestions || []).slice(0, 6);
          memo.set(q, items);
          active = -1;
          render();
        })
        .catch(function (error) {
          if (error.name !== "AbortError" && localRequestId === requestId) {
            list.textContent = "DaData недоступна. Введите адрес вручную.";
            list.hidden = false;
          }
        });
    }

    input.addEventListener("input", function () {
      if (timer) window.clearTimeout(timer);
      if (controller) controller.abort();
      const q = input.value.trim();
      if (q.length < 4) {
        hide();
        return;
      }
      timer = window.setTimeout(function () { load(q); }, 600);
    });

    input.addEventListener("keydown", function (event) {
      if (list.hidden || !items.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        active = event.key === "ArrowDown"
          ? (active + 1) % items.length
          : (active - 1 + items.length) % items.length;
        render();
      } else if (event.key === "Enter" && active >= 0) {
        event.preventDefault();
        choose(items[active]);
      } else if (event.key === "Escape") {
        hide();
      }
    });

    document.addEventListener("click", function (event) {
      if (!field.contains(event.target)) hide();
    });
  }

  function setupBankLookup(input) {
    if (!input || !bankUrl) return;
    const field = input.closest(".field");
    if (!field || field.querySelector(".dadata-bank-lookup")) return;
    const row = document.createElement("div");
    row.className = "dadata-bank-lookup";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = "Заполнить по БИК";
    const status = document.createElement("span");
    status.className = "field-help";
    status.setAttribute("aria-live", "polite");
    row.appendChild(button);
    row.appendChild(status);
    field.appendChild(row);

    function setStatus(message, isError) {
      status.className = isError ? "field-help error" : "field-help";
      status.textContent = message;
    }

    button.addEventListener("click", function () {
      const bic = input.value.replace(/\D/g, "");
      if (bic.length !== 9) {
        setStatus("БИК должен содержать 9 цифр.", true);
        return;
      }
      button.disabled = true;
      setStatus("Ищу банк…", false);
      const url = bankUrl + "?bik=" + encodeURIComponent(bic) + "&scope=" + encodeURIComponent(scope);
      fetch(url, {headers: {"Accept": "application/json"}})
        .then(function (response) { return response.json(); })
        .then(function (data) {
          if (!data.ok) {
            setStatus(data.error || "Банк не найден.", true);
            return;
          }
          Object.entries(data.fields || {}).forEach(function (entry) {
            setField(entry[0], entry[1]);
          });
          let message = data.message || "Банк найден.";
          if (data.status_label) message += " Статус: " + data.status_label + ".";
          if (data.cached) message += " Данные из кэша.";
          setStatus(message, false);
        })
        .catch(function () {
          setStatus("DaData недоступна. Заполните реквизиты вручную.", true);
        })
        .finally(function () {
          button.disabled = false;
        });
    });
  }

  setupAddressSuggestions(addressInput);
  setupBankLookup(document.getElementById("id_bik"));
})();
