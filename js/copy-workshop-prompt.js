const copyLink = document.getElementById("copy-prompt");
const source = document.getElementById("full-prompt");
const statusText = document.getElementById("copy-status");
// The copied prompt must work outside this page, including on repository subpaths.
for (const link of source.querySelectorAll("a[href]")) {
  link.textContent = link.href;
}

copyLink.addEventListener("click", async event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const paragraphs = Array.from(source.querySelectorAll("p"), p => p.textContent.trim());
  try {
    await navigator.clipboard.writeText(paragraphs.join("\n\n"));
    statusText.textContent = "Copied.";
  } catch {
    window.location.hash = "full-prompt";
    source.focus();
    const range = document.createRange();
    range.selectNodeContents(source);
    const selection = window.getSelection();
    if (selection) {
      selection.removeAllRanges();
      selection.addRange(range);
    }
    statusText.textContent = "Use your device’s copy command to copy the prompt below.";
  }
});
