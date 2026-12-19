// Apply the host's signed-in account setting to the native TapDB 14.2 viewer.
(() => {
  "use strict";
  const root = document.documentElement;
  const typography = window.DayhoffTypography;
  function markOffset(offset) {
    root.toggleAttribute("data-dayhoff-font-adjusted", offset !== 0);
  }
  document.addEventListener("dayhoff:typography", event => {
    markOffset(event.detail.font_size_offset_px);
  });
  markOffset(typography.pixels(1) - 1);
  typography.refresh().catch(error => console.error("Unable to load account text size", error));

  const container = document.getElementById("tapdb-graph");
  if (!container) return;
  let boundGraph = null;
  function bindGraph() {
    const cy = window.cy;
    if (!cy || cy === boundGraph || cy.destroyed() || cy.container() !== container) return;
    boundGraph = cy;
    const graphText = window.DayhoffCytoscapeTypography;
    cy.style()
      .selector("node").style("font-size", graphText.font(11))
      .selector("edge").style("font-size", graphText.font(16));
    graphText.observe(cy);
  }
  // TapDB replaces the Cytoscape instance when a graph is opened or reloaded.
  // Its canvas attaches directly under the graph mount during initialization.
  new MutationObserver(bindGraph).observe(container, {childList: true});
  bindGraph();
})();
