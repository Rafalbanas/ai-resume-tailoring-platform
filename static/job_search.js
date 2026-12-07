// Enhance the search form without submitting it or modifying existing results.
const jobSearchForm = document.querySelector(".job-search-form");
if (jobSearchForm) {
  const summary = jobSearchForm.querySelector(".job-active-filters");
  const chips = summary.querySelector(".job-filter-chips");
  const fields = [...jobSearchForm.querySelectorAll("[data-job-filter]:not(:disabled)")];
  const sources = fields.filter(field => field.name === "providers");
  const quickDates = jobSearchForm.querySelector("[data-job-quick-dates]");
  const dateButtons = [...quickDates.querySelectorAll("[data-job-days]")];
  const postedDays = jobSearchForm.elements.namedItem("posted_days");

  function filterLabel(field) {
    if (field.type === "checkbox") return field.checked ? field.dataset.jobFilter : "";
    if (!field.value.trim()) return "";
    const value = field.tagName === "SELECT" ? field.selectedOptions[0].textContent : field.value.trim();
    return `${field.dataset.jobFilter}: ${value}`;
  }

  function updateFilters() {
    const allSources = sources.every(source => source.checked);
    const items = [];
    for (const field of fields) {
      if (allSources && field.name === "providers") continue;
      const label = filterLabel(field);
      if (!label) continue;
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary job-filter-chip";
      button.textContent = `${label} ×`;
      button.setAttribute("aria-label", `Remove filter: ${label}`);
      button.addEventListener("click", () => {
        if (field.type === "checkbox") field.checked = false;
        else field.value = "";
        if (field.name === "cities") jobSearchForm.elements.namedItem("radius_km").value = "";
        field.focus();
        updateFilters();
      });
      item.append(button);
      items.push(item);
    }
    chips.replaceChildren(...items);
    summary.hidden = !items.length;
    for (const button of dateButtons) {
      button.setAttribute("aria-pressed", String(postedDays.value === button.dataset.jobDays));
    }
  }

  for (const button of dateButtons) {
    button.addEventListener("click", () => {
      const days = button.dataset.jobDays;
      postedDays.value = postedDays.value === days ? "" : days;
      updateFilters();
    });
  }
  quickDates.hidden = false;
  jobSearchForm.addEventListener("input", updateFilters);
  window.addEventListener("pageshow", updateFilters);
  updateFilters();
}

const jobBatchForm = document.getElementById("job-batch-form");
if (jobBatchForm) {
  const offers = [...jobBatchForm.elements].filter(field => field.name === "offer_keys");
  const generate = jobBatchForm.querySelector("button[type=submit]");
  const clear = jobBatchForm.querySelector("[data-clear-selection]");
  const status = jobBatchForm.querySelector("[data-selection-count]");
  const max = Number(jobBatchForm.dataset.maxSelected);
  function updateSelection() {
    const count = offers.filter(offer => offer.checked).length;
    status.textContent = count > max ? `${count} selected — choose at most ${max}.` : `${count} selected`;
    generate.disabled = count === 0 || count > max;
    clear.disabled = count === 0;
  }
  for (const offer of offers) offer.addEventListener("change", updateSelection);
  clear.addEventListener("click", () => {
    for (const offer of offers) offer.checked = false;
    offers[0]?.focus();
    updateSelection();
  });
  clear.hidden = false;
  window.addEventListener("pageshow", updateSelection);
  updateSelection();
}
