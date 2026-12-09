(() => {
  const main = document.querySelector("main.features-page-main");
  if (!main) return;

  const themes = ["violet", "blue", "teal", "amber", "indigo", "rose", "cyan", "gold"];
  const visuals = [
    '<div class="fv-window"><div class="fv-window-head"><b>BOM REVIEW</b><span>ILLUSTRATIVE SAMPLE</span></div><div class="fv-table"><div class="fv-row fv-row-head"><span>ROW</span><span>IDENTITY</span><span>REVIEW</span></div><div class="fv-row"><strong>U3</strong><span>Exact MPN</span><em>Matched</em></div><div class="fv-row"><strong>R14</strong><span>Supplier data</span><em class="fv-warn">Check</em></div><div class="fv-row"><strong>C02</strong><span>Lifecycle</span><em class="fv-neutral">Unknown</em></div></div><div class="fv-window-foot"><span>Evidence stays linked to the BOM row</span></div></div>',
    '<div class="fv-decision"><div class="fv-window-head"><b>DECISION RECORD</b><span>REVISION LINKED</span></div><div class="fv-decision-flow"><div><i>01</i><strong>Evidence</strong><small>Sources attached</small></div><span class="fv-connector"></span><div><i>02</i><strong>Owner</strong><small>Reviewer assigned</small></div><span class="fv-connector"></span><div><i>03</i><strong>Action</strong><small>Rationale saved</small></div></div><div class="fv-decision-note"><b>Review history</b><span>Decision context stays with its revision</span></div></div>',
    '<div class="fv-monitor"><div class="fv-window-head"><b>SELECTED PARTS</b><span>MONITORING</span></div><div class="fv-signal"><i class="fv-signal-dot"></i><div><strong>Lifecycle</strong><small>Change signal</small></div><span>Review</span></div><div class="fv-signal"><i class="fv-signal-dot fv-signal-dot--green"></i><div><strong>Availability</strong><small>Supplier snapshot</small></div><span>Current</span></div><div class="fv-signal"><i class="fv-signal-dot fv-signal-dot--blue"></i><div><strong>Lead time</strong><small>Source-reported</small></div><span>View</span></div><div class="fv-monitor-foot">Opt-in checks · evidence can vary by source</div></div>',
    '<div class="fv-workflow"><div class="fv-window-head"><b>CONNECTED WORKFLOW</b><span>ENGINEERING TOOLS</span></div><div class="fv-flow-node"><i>01</i><strong>KiCad</strong><small>Open board</small></div><span class="fv-flow-arrow">→</span><div class="fv-flow-node fv-flow-node--active"><i>02</i><strong>Cadivor</strong><small>BOM review</small></div><span class="fv-flow-arrow">→</span><div class="fv-flow-node"><i>03</i><strong>API / Webhook</strong><small>Custom workflow</small></div><div class="fv-workflow-foot"><span>CSV</span><span>XLSX</span><span>Workspace API</span></div></div>',
    '<div class="fv-review"><div class="fv-window-head"><b>ENGINEERING REVIEW</b><span>PART CONTEXT</span></div><div class="fv-review-doc"><div class="fv-pdf"><b>PDF</b><span>Datasheet</span><i></i><i></i><i></i></div><div class="fv-question"><small>QUESTION</small><strong>Which specification needs a closer look?</strong><span>Answer linked to document evidence</span></div></div><div class="fv-impact"><span>Saved designs containing this part</span><b>Impact view</b><i>↗</i></div></div>',
    '<div class="fv-evidence"><div class="fv-window-head"><b>EVIDENCE CHECK</b><span>READ THE SOURCE</span></div><div class="fv-evidence-row"><span>Part identity</span><b>Exact MPN</b><i>✓</i></div><div class="fv-evidence-row"><span>Source and date</span><b>Shown</b><i>✓</i></div><div class="fv-evidence-row"><span>Missing field</span><b>Still unknown</b><i class="fv-evidence-hollow">•</i></div><div class="fv-evidence-note">Coverage is stated per source and component</div></div>',
    '<div class="fv-compare"><div class="fv-window-head"><b>PART REVIEW</b><span>COMPARE CANDIDATES</span></div><div class="fv-compare-columns"><div><span>CURRENT PART</span><strong>Manufacturer part</strong><small>Identity evidence</small><i>Review attributes</i></div><div class="fv-compare-link">↔</div><div class="fv-compare-candidate"><span>CANDIDATE</span><strong>Possible alternate</strong><small>Fit not yet confirmed</small><i>Engineering review</i></div></div><div class="fv-compare-foot">Similarity is a starting point, not approval</div></div>',
    '<div class="fv-cost"><div class="fv-window-head"><b>BUILD SCENARIO</b><span>COST & SUPPLY</span></div><div class="fv-cost-chart"><div><span>Saved prices</span><i style="--bar:78%"></i></div><div><span>Build quantity</span><i style="--bar:58%"></i></div><div><span>Known stock</span><i style="--bar:36%"></i></div></div><div class="fv-cost-foot"><span>Price coverage</span><b>Review source snapshots</b></div><div class="fv-cost-caption">Illustrative relationship · no live quote</div></div>'
  ];

  const sections = Array.from(main.querySelectorAll(":scope > .seo-section"));
  sections.forEach((section, groupIndex) => {
    const grid = Array.from(section.children).find((child) => child.classList && child.classList.contains("seo-grid"));
    if (!grid) return;
    const cards = Array.from(grid.children).filter((child) => child.matches && child.matches(".seo-card"));
    if (!cards.length) return;

    const theme = themes[groupIndex % themes.length];
    const heading = section.querySelector("h2");
    const headingText = heading ? heading.textContent.trim() : "Cadivor features";
    section.classList.add("features-explorer-section", "features-explorer-section--" + theme);
    if (groupIndex % 2) section.classList.add("features-explorer-section--alternate");

    const explorer = document.createElement("div");
    explorer.className = "features-explorer";

    const tabs = document.createElement("div");
    tabs.className = "features-explorer-tabs";
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-orientation", "vertical");
    tabs.setAttribute("aria-label", headingText + " features");

    const stage = document.createElement("div");
    stage.className = "features-explorer-stage";
    if (groupIndex % 2) stage.classList.add("is-alternate");

    const visual = document.createElement("div");
    visual.className = "features-explorer-visual";
    visual.setAttribute("aria-hidden", "true");
    visual.innerHTML = visuals[groupIndex % visuals.length];

    const visualCaption = document.createElement("p");
    visualCaption.className = "features-explorer-caption";
    visualCaption.textContent = "Illustrative workflow · not a live product screen";

    const panels = document.createElement("div");
    panels.className = "features-explorer-panels";
    const tabButtons = [];

    cards.forEach((card, cardIndex) => {
      const idBase = "features-group-" + (groupIndex + 1) + "-item-" + (cardIndex + 1);
      const kicker = card.querySelector(".seo-kicker");
      const title = card.querySelector("h3");
      const kickerText = kicker ? kicker.textContent.trim() : "FEATURE";
      const titleText = title ? title.textContent.trim() : kickerText;

      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = "features-explorer-tab";
      tab.id = idBase + "-tab";
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", idBase + "-panel");
      tab.setAttribute("aria-selected", cardIndex === 0 ? "true" : "false");
      tab.tabIndex = cardIndex === 0 ? 0 : -1;

      const tabKicker = document.createElement("span");
      tabKicker.className = "features-explorer-tab-kicker";
      tabKicker.textContent = kickerText;
      const tabTitle = document.createElement("span");
      tabTitle.className = "features-explorer-tab-title";
      tabTitle.textContent = titleText;
      const tabArrow = document.createElement("span");
      tabArrow.className = "features-explorer-tab-arrow";
      tabArrow.setAttribute("aria-hidden", "true");
      tabArrow.textContent = "↗";
      tab.append(tabKicker, tabTitle, tabArrow);

      card.classList.add("features-explorer-panel");
      card.id = idBase + "-panel";
      card.setAttribute("role", "tabpanel");
      card.setAttribute("aria-labelledby", tab.id);
      card.tabIndex = 0;
      card.hidden = cardIndex !== 0;

      tab.addEventListener("click", () => activate(cardIndex, false));
      tabs.append(tab);
      panels.append(card);
      tabButtons.push(tab);
    });

    function activate(activeIndex, moveFocus) {
      tabButtons.forEach((button, index) => {
        const active = index === activeIndex;
        button.setAttribute("aria-selected", active ? "true" : "false");
        button.tabIndex = active ? 0 : -1;
        panels.children[index].hidden = !active;
      });
      if (moveFocus) tabButtons[activeIndex].focus();
    }

    tabs.addEventListener("keydown", (event) => {
      const currentIndex = tabButtons.indexOf(event.target.closest('[role="tab"]'));
      if (currentIndex < 0) return;
      let nextIndex = currentIndex;
      if (event.key === "ArrowDown" || event.key === "ArrowRight") nextIndex = (currentIndex + 1) % tabButtons.length;
      else if (event.key === "ArrowUp" || event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + tabButtons.length) % tabButtons.length;
      else if (event.key === "Home") nextIndex = 0;
      else if (event.key === "End") nextIndex = tabButtons.length - 1;
      else return;
      event.preventDefault();
      activate(nextIndex, true);
    });

    const visualWrap = document.createElement("div");
    visualWrap.className = "features-explorer-visual-wrap";
    visualWrap.append(visual, visualCaption);
    const panelWrap = document.createElement("div");
    panelWrap.className = "features-explorer-panel-wrap";
    panelWrap.append(panels);
    stage.append(visualWrap, panelWrap);
    explorer.append(tabs, stage);
    grid.replaceWith(explorer);
  });
})();