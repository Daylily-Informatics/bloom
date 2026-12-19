/* Shared page navigation. Business actions are owned by the published APIs. */
(() => {
  "use strict";
  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.querySelector(".menu-toggle"), nav = document.querySelector(".header-nav");
    if (toggle && nav) toggle.addEventListener("click", () => {
      const open = nav.classList.toggle("active"); toggle.setAttribute("aria-expanded", String(open));
    });
    document.addEventListener("keydown", event => {
      const active = document.activeElement;
      const editing = active && (["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName) || active.isContentEditable);
      if (event.key === "/" && !editing) {
        const search = document.querySelector('input[type="search"]');
        if (search) { event.preventDefault(); search.focus(); }
      }
      if (event.key === "Escape" && toggle && nav) {
        nav.classList.remove("active"); toggle.setAttribute("aria-expanded", "false");
      }
    });
  });
})();
