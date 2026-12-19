// Where a photo goes in a panel of the viewer, at Fit and at 100% (F7, F8). Numbers only: no
// page here. A view is {zoom: "fit" | "full", x, y}: `x` and `y` are the fraction of the photo
// at the middle of each panel, from 0 to 1, the same for every panel so that they look at the
// same place. Sizes are {w, h}; boxes are {left, top, width, height} in CSS px, within a panel.

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

/** The whole photo as large as the panel lets it be, in the middle (`object-fit: contain`). */
export function fitBox(photo, panel) {
  const scale = Math.min(panel.w / photo.w, panel.h / photo.h);
  const width = photo.w * scale;
  const height = photo.h * scale;
  return { left: (panel.w - width) / 2, top: (panel.h - height) / 2, width, height };
}

/** One axis at 100%: the view's point in the middle of the panel, but no mat inside the photo
 * where the photo is larger than the panel; in the middle where it is smaller. */
function place(length, room, at) {
  if (length <= room) return (room - length) / 2;
  return clamp(room / 2 - at * length, room - length, 0);
}

/** The photo at one of its pixels to one pixel of the screen (`dpr`: devicePixelRatio). */
export function fullBox(photo, panel, view, dpr) {
  const width = photo.w / dpr;
  const height = photo.h / dpr;
  return {
    left: place(width, panel.w, view.x),
    top: place(height, panel.h, view.y),
    width,
    height,
  };
}

/** The view kept within the photo: `x` and `y` from 0 to 1. */
export function clampView(view) {
  return { ...view, x: clamp(view.x, 0, 1), y: clamp(view.y, 0, 1) };
}

/** A drag of `dx`, `dy` CSS px over `photo` at 100%: the photo follows the pointer. Every panel
 * then shows the same fraction, each moved by its own scale. */
export function panBy(view, dx, dy, photo, dpr) {
  const x = view.x - (dx * dpr) / photo.w;
  const y = view.y - (dy * dpr) / photo.h;
  return clampView({ ...view, x, y });
}

/** The fraction of the photo under a click, `box` being where the photo is on the page. */
export function pointAt(box, clientX, clientY) {
  return {
    x: clamp((clientX - box.left) / box.width, 0, 1),
    y: clamp((clientY - box.top) / box.height, 0, 1),
  };
}
