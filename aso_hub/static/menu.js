// The side menu on narrow screens: the menu button opens it; Escape, the dimmed page
// behind it or the button again closes it. On wide screens the menu is always shown.
const button = document.querySelector("[data-menu]");
const side = button && document.getElementById(button.getAttribute("aria-controls"));
if (button && side) {
  const set = (open) => {
    button.setAttribute("aria-expanded", String(open));
    document.body.classList.toggle("menu-open", open);
    if (open) side.querySelector("a")?.focus();
    // Closing hides the menu, so focus inside it would be lost: give it back to the button.
    else if (side.contains(document.activeElement)) button.focus();
  };
  button.addEventListener("click", () => set(button.getAttribute("aria-expanded") !== "true"));
  document.querySelector("[data-menu-close]")?.addEventListener("click", () => set(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && button.getAttribute("aria-expanded") === "true") set(false);
  });
}
