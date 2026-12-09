/* Munshi landing page: the "one morning" film plays as you scroll. Five chapters; the scrubber shows
   where you are and jumps to a chapter. Without JavaScript, or with reduced motion, every chapter is
   shown at once as a still picture. */
"use strict";

(() => {
  const film = document.querySelector(".film");
  if (!film || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const stage = film.querySelector(".stage");
  const CHAPTERS = 5;
  film.classList.add("playing");

  const span = () => Math.max(1, film.offsetHeight - window.innerHeight);
  let queued = false;

  function update() {
    queued = false;
    const p = Math.min(1, Math.max(0, -film.getBoundingClientRect().top / span()));
    stage.style.setProperty("--p", p.toFixed(4));
    // chapter 0 until the stage is pinned and the reader starts scrolling, so chapter 1 plays in view
    const scene = p < 0.03 ? 0 : Math.min(CHAPTERS, Math.floor(p * CHAPTERS * 0.999) + 1);
    if (stage.dataset.scene === String(scene)) return;
    stage.dataset.scene = String(scene);
    for (let n = 1; n <= CHAPTERS; n += 1) stage.classList.toggle(`at-${n}`, n <= scene);
    for (const b of film.querySelectorAll("[data-chapter]")) {
      b.toggleAttribute("aria-current", b.dataset.chapter === String(Math.max(1, scene)));
    }
  }

  window.addEventListener("scroll", () => {
    if (!queued) { queued = true; requestAnimationFrame(update); }
  }, { passive: true });
  window.addEventListener("resize", update);
  for (const b of film.querySelectorAll("[data-chapter]")) {
    b.addEventListener("click", () => {
      const n = Number(b.dataset.chapter);
      window.scrollTo({ top: film.offsetTop + span() * ((n - 1) / CHAPTERS + 0.1 / CHAPTERS), behavior: "smooth" });
    });
  }
  stage.dataset.scene = "";
  update();
})();
