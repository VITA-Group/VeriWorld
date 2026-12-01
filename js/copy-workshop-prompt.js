const copyLink = document.getElementById("copy-prompt");
const source = document.getElementById("full-prompt");
const statusText = document.getElementById("copy-status");
const kitLink = document.getElementById("prompt-kit-url");

// Give the coding agent a usable kit URL on both localhost and project sites.
kitLink.textContent = kitLink.href;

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
