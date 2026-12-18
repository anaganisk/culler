// Making elements. Text is only ever added as text, never as HTML.

const SVG = "http://www.w3.org/2000/svg";

const isNothing = (value) => value === null || value === undefined || value === false;

/**
 * An element. `props` are properties where the element has them, else attributes. Any prop or
 * child that is null, undefined or false is left out, so `condition && child` works; for an
 * attribute that says "false", such as aria-expanded, pass the word.
 */
export function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (isNothing(value)) continue;
    if (name === "dataset") Object.assign(node.dataset, value);
    // Some properties, such as `list` and `form`, can only be read: those are attributes.
    else if (!(name in node && Reflect.set(node, name, value))) node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => !isNothing(child)));
  return node;
}

/** The same for drawings, where everything is an attribute. */
export function svg(tag, attributes, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (!isNothing(value)) node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => !isNothing(child)));
  return node;
}

/**
 * Gives the focus back to an element that had it. If the page was drawn again since, that is
 * the new element with the same id. If there is none, or it can't take the focus because it is
 * disabled, the main heading gets it.
 */
export function focusAgain(element) {
  let target = element;
  if (!target.isConnected) target = element.id ? document.getElementById(element.id) : null;
  target?.focus({ preventScroll: true });
  // A control disabled where it is may still be the active element, but it can't be used.
  if (target && !target.disabled && document.activeElement === target) return;
  const heading = document.querySelector("main h1");
  if (!heading) return;
  heading.tabIndex = -1; // scripts may focus it, Tab doesn't stop there
  heading.focus({ preventScroll: true });
}
