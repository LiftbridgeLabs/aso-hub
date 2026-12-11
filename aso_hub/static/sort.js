// The overview table sorts in the browser, with no reload. Each heading's link names the
// order a tap asks for ("downloads", or "-downloads" for the other way); without this
// script the link still works, just slower, because the hub rebuilds the page.
const SORT_DAYS = 365;

// The rows in the order `choice` asks for, the same order the hub gives: name A to Z,
// numbers highest first; a leading "-" flips it. Rows with no value go last, by name;
// ties keep name order. `value(row, key)` is a number or null.
function orderRows(rows, choice, value) {
  const key = choice.replace(/^-/, "");
  let highFirst = key !== "name";
  if (choice.startsWith("-")) highFirst = !highFirst;
  const byName = [...rows].sort((a, b) => value(a, "name") - value(b, "name"));
  const known = byName.filter((r) => value(r, key) !== null);
  known.sort((a, b) => (highFirst ? value(b, key) - value(a, key) : value(a, key) - value(b, key)));
  return known.concat(byName.filter((r) => value(r, key) === null));
}

function setUpSorting(table) {
  const body = table.tBodies[0];
  const value = (row, key) => {
    const text = row.dataset[key];
    return text === undefined || text === "" ? null : Number(text);
  };
  const show = (choice) => {
    const key = choice.replace(/^-/, "");
    const lowFirst = (key === "name") !== choice.startsWith("-");
    for (const link of table.querySelectorAll("a[data-sort]")) {
      const on = link.dataset.sort === key;
      const th = link.closest("th");
      if (on) th.setAttribute("aria-sort", lowFirst ? "ascending" : "descending");
      else th.removeAttribute("aria-sort");
      link.classList.toggle("on", on);
      link.setAttribute("href", "?sort=" + (on && !choice.startsWith("-") ? "-" : "") + link.dataset.sort);
      link.textContent = link.dataset.label;
      if (on) {
        const arrow = document.createElement("span");
        arrow.setAttribute("aria-hidden", "true");
        arrow.textContent = lowFirst ? " ▲" : " ▼";
        link.append(arrow);
      }
    }
  };
  table.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-sort]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    const choice = new URLSearchParams(link.getAttribute("href").slice(1)).get("sort");
    body.append(...orderRows([...body.rows], choice, value));
    show(choice);
    const secure = location.protocol === "https:" ? "; secure" : "";
    document.cookie = `sort=${choice}; path=/; max-age=${SORT_DAYS * 86400}; samesite=lax${secure}`;
    const url = new URL(location.href);
    url.searchParams.set("sort", choice);
    history.replaceState(null, "", url);
  });
}

if (typeof document !== "undefined") {
  for (const table of document.querySelectorAll("table[data-sortable]")) setUpSorting(table);
}
if (typeof module !== "undefined") module.exports = { orderRows };
