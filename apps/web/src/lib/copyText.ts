/** Copy text using the Clipboard API, with a fallback for embedded pages. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Clipboard access can be denied by the embedding page or browser.
  }

  let field: HTMLTextAreaElement | undefined;
  const previousFocus = document.activeElement;
  try {
    field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.left = "-9999px";
    field.style.top = "0";
    document.body.appendChild(field);
    field.focus();
    field.select();
    field.setSelectionRange(0, field.value.length);
    return typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    return false;
  } finally {
    field?.remove();
    if (previousFocus instanceof HTMLElement) {
      try {
        previousFocus.focus();
      } catch {
        // Restoring focus is optional.
      }
    }
  }
}
