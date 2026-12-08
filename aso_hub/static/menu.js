// The side menu on narrow screens: the menu button opens it; Escape, the dimmed page
// behind it or the button again closes it. On wide screens the menu is always shown.
const button = document.querySelector("[data-menu]");
if (button) {
  const set = (open) => {
    button.setAttribute("aria-expanded", String(open));
    document.body.classList.toggle("menu-open", open);
  };
  button.addEventListener("click", () => set(button.getAttribute("aria-expanded") !== "true"));
  document.querySelector("[data-menu-close]")?.addEventListener("click", () => set(false));
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") set(false); });
}
