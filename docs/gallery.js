const previews = [...document.querySelectorAll(".preview")];
const dialog = document.querySelector("dialog");
const viewer = document.querySelector(".viewer");
const slide = document.querySelector("#slide");
const title = document.querySelector("#slide-title");
const position = document.querySelector("#position");
const fullscreen = document.querySelector("#fullscreen");
const keys = document.querySelector(".keys");
let active = 0;
let returnFocus;

function show(index) {
  active = (index + previews.length) % previews.length;
  const preview = previews[active];
  slide.src = preview.href;
  slide.alt = preview.querySelector("img").alt;
  title.textContent = preview.querySelector("h2").textContent;
  position.textContent = `${active + 1} of ${previews.length}`;
}

function openPreview(index) {
  returnFocus = previews[index];
  show(index);
  if (!dialog.open) dialog.showModal();
}

function openLinkedPreview() {
  if (typeof dialog.showModal !== "function" || !location.hash) return;
  const index = previews.findIndex((preview) => `#${preview.id}` === location.hash);
  if (index !== -1) openPreview(index);
}

for (const [index, preview] of previews.entries()) {
  preview.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey ||
        typeof dialog.showModal !== "function") return;
    event.preventDefault();
    openPreview(index);
  });
}

document.querySelector("#close").addEventListener("click", () => dialog.close());
document.querySelector("#previous").addEventListener("click", () => show(active - 1));
document.querySelector("#next").addEventListener("click", () => show(active + 1));

document.addEventListener("keydown", (event) => {
  if (!dialog.open || event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    show(active + (event.key === "ArrowRight" ? 1 : -1));
  }
});

fullscreen.hidden = !document.fullscreenEnabled || !viewer.requestFullscreen;
fullscreen.addEventListener("click", async () => {
  try {
    if (document.fullscreenElement === viewer) {
      await document.exitFullscreen();
    } else {
      await viewer.requestFullscreen();
    }
  } catch (error) {
    fullscreen.textContent = "Fullscreen unavailable";
    fullscreen.disabled = true;
  }
});

document.addEventListener("fullscreenchange", () => {
  const expanded = document.fullscreenElement === viewer;
  fullscreen.textContent = expanded ? "Exit fullscreen" : "Fullscreen";
  keys.textContent = expanded ? "← / → to browse · Esc exits fullscreen" : "← / → to browse · Esc to close";
});

dialog.addEventListener("close", () => {
  if (document.fullscreenElement === viewer) {
    document.exitFullscreen().catch(() => {});
  }
  returnFocus?.focus();
});

window.addEventListener("hashchange", openLinkedPreview);
openLinkedPreview();
