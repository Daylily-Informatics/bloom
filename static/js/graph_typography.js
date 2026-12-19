// Cytoscape sizes are graph units. Apply the account offset in displayed CSS pixels.
(() => {
  "use strict";

  function atZoom(base, zoom) {
    return window.DayhoffTypography.pixels(base * zoom) / zoom;
  }

  function font(base) {
    return element => atZoom(base, element.cy().zoom());
  }

  function observe(cy, updateImages) {
    let frame = null;
    function redraw() {
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null;
      if (cy.destroyed()) return;
      cy.style().update();
      if (updateImages) updateImages(cy.zoom());
    }
    function zoomChanged() {
      if (window.DayhoffTypography.pixels(1) !== 1 && frame === null) {
        frame = requestAnimationFrame(redraw);
      }
    }
    cy.on("zoom", zoomChanged);
    document.addEventListener("dayhoff:typography", redraw);
    cy.one("destroy", () => {
      if (frame !== null) cancelAnimationFrame(frame);
      document.removeEventListener("dayhoff:typography", redraw);
    });
    redraw();
  }

  window.DayhoffCytoscapeTypography = Object.freeze({ atZoom, font, observe });
})();
