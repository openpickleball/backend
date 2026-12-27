/* The two buttons of the chart demo page (#805), with DEBUG on only. */

const panel = document.getElementById("charts-demo");
let step = Number(panel.dataset.step);

async function nextPanel() {
  const response = await fetch(`?step=${step + 1}`);
  if (!response.ok) {
    throw new Error(`The page answered ${response.status}.`);
  }
  step += 1;
  const page = new DOMParser().parseFromString(await response.text(), "text/html");
  return page.getElementById("charts-demo").innerHTML;
}

document.getElementById("charts-demo-refresh").addEventListener("click", async () => {
  window.OpenCharts.refresh(panel, await nextPanel());
});

document.getElementById("charts-demo-swap").addEventListener("click", async () => {
  // As HTMX would: new elements, and no call to charts.js.
  panel.innerHTML = await nextPanel();
});

document.getElementById("charts-demo-controls").hidden = false;
