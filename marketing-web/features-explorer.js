(() => {
  const main = document.querySelector("main.features-page-main");
  if (!main) return;

  const sourceSections = Array.from(main.querySelectorAll(".seo-section")).filter(section => section.querySelector(".seo-grid"));
  if (sourceSections.length < 8) return;

  const groups = [
    {
      key: "analyze",
      label: "Analyze a BOM",
      hint: "Find issues and context",
      summary: "Start with a real or sample BOM, then inspect part documents and find the saved designs affected by a component.",
      sections: [0, 4],
      visual: '<div class="fv-window"><div class="fv-window-head"><b>BOM REVIEW</b><span>ILLUSTRATIVE SAMPLE</span></div><div class="fv-table"><div class="fv-row fv-row-head"><span>ROW</span><span>IDENTITY</span><span>REVIEW</span></div><div class="fv-row"><strong>U3</strong><span>Exact MPN</span><em>Matched</em></div><div class="fv-row"><strong>R14</strong><span>Supplier data</span><em class="fv-warn">Check</em></div><div class="fv-row"><strong>C02</strong><span>Lifecycle</span><em class="fv-neutral">Unknown</em></div></div><div class="fv-window-foot"><span>Evidence stays linked to the BOM row</span></div></div>'
    },
    {
      key: "decide",
      label: "Decide with evidence",
      hint: "Compare and record rationale",
      summary: "Keep rationale and review state with the record, then compare candidate identities and saved offers before sourcing.",
      sections: [1, 6],
      visual: '<div class="fv-decision"><div class="fv-window-head"><b>DECISION RECORD</b><span>REVISION LINKED</span></div><div class="fv-decision-flow"><div><i>01</i><strong>Evidence</strong><small>Sources attached</small></div><span class="fv-connector"></span><div><i>02</i><strong>Owner</strong><small>Reviewer assigned</small></div><span class="fv-connector"></span><div><i>03</i><strong>Action</strong><small>Rationale saved</small></div></div><div class="fv-decision-note"><b>Review history</b><span>Decision context stays with its revision</span></div></div>'
    },
    {
      key: "monitor",
      label: "Monitor component risk",
      hint: "Follow changes and coverage",
      summary: "Track selected parts over time while keeping supplier coverage, lifecycle evidence, and unknown values visible.",
      sections: [2, 5],
      visual: '<div class="fv-monitor"><div class="fv-window-head"><b>SELECTED PARTS</b><span>MONITORING</span></div><div class="fv-signal"><i class="fv-signal-dot"></i><div><strong>Lifecycle</strong><small>Change signal</small></div><span>Review</span></div><div class="fv-signal"><i class="fv-signal-dot fv-signal-dot--green"></i><div><strong>Availability</strong><small>Supplier snapshot</small></div><span>Current</span></div><div class="fv-signal"><i class="fv-signal-dot fv-signal-dot--blue"></i><div><strong>Lead time</strong><small>Source-reported</small></div><span>View</span></div><div class="fv-monitor-foot">Opt-in checks · evidence can vary by source</div></div>'
    },
    {
      key: "connect",
      label: "Connect and plan",
      hint: "Bring data in, plan ahead",
      summary: "Bring BOMs in from engineering tools, then estimate cost and supply exposure using the evidence available for a build.",
      sections: [3, 7],
      visual: '<div class="fv-workflow"><div class="fv-window-head"><b>CONNECTED WORKFLOW</b><span>ENGINEERING TOOLS</span></div><div class="fv-flow-node"><i>01</i><strong>KiCad</strong><small>Open board</small></div><span class="fv-flow-arrow">→</span><div class="fv-flow-node fv-flow-node--active"><i>02</i><strong>Cadivor</strong><small>BOM review</small></div><span class="fv-flow-arrow">→</span><div class="fv-flow-node"><i>03</i><strong>API / Webhook</strong><small>Custom workflow</small></div><div class="fv-workflow-foot"><span>CSV</span><span>XLSX</span><span>Workspace API</span></div></div>'
    }
  ];

  const families = sourceSections.map((section, index) => ({
    section,
    index,
    id: section.id,
    heading: section.querySelector("h2")?.textContent.trim() || "Features",
    cards: Array.from(section.querySelectorAll(".seo-card")),
    notes: Array.from(section.querySelectorAll(":scope > .seo-note"))
  }));

  if (groups.some(group => group.sections.some(index => !families[index] || !families[index].cards.length))) return;

  const make = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };

  const journey = make("div", "features-journey-list");
  journey.setAttribute("role", "region");
  journey.setAttribute("aria-label", "Cadivor features by workflow");
  const anchorGroups = new Map();
  const anchorTabs = new Map();
  const stageModels = [];
  let featureCounter = 0;

  groups.forEach((group, index) => {
    const stage = make("section", `seo-section features-journey-section features-journey--${group.key}`);
    stage.id = `workflow-${group.key}`;
    stage.setAttribute("aria-labelledby", `${stage.id}-heading`);

    const layout = make("div", "features-journey-layout");
    const intro = make("div", "features-journey-intro");
    const introEyebrow = make("p", "features-journey-intro-eyebrow", `WORKFLOW ${String(index + 1).padStart(2, "0")} / 04`);
    const number = make("span", "features-journey-stage-number", String(index + 1).padStart(2, "0"));
    const heading = make("h2", "", group.label);
    heading.id = `${stage.id}-heading`;
    const hint = make("p", "features-journey-stage-hint", group.hint);
    const summary = make("p", "features-journey-summary", group.summary);
    intro.append(introEyebrow, number, heading, hint, summary);

    const menuColumn = make("div", "features-journey-menu-column");
    menuColumn.append(make("p", "features-journey-column-label", "FEATURES IN THIS WORKFLOW"));
    const menusByFamily = make("div", "features-journey-families");
    const panels = make("div", "features-journey-panels");
    const tabs = [];
    const groupNotes = [];
    const stageModel = { stage, tabs, panels: [] };

    group.sections.forEach(familyIndex => {
      const family = families[familyIndex];
      const familyBlock = make("section", "features-journey-family");
      const familyHeading = make("h3", "features-journey-family-heading", family.heading);
      if (family.id) {
        familyHeading.id = family.id;
        anchorGroups.set(family.id, stage);
      } else {
        familyHeading.id = `features-journey-family-${index}-${familyIndex}`;
      }
      familyBlock.append(familyHeading);

      const tabList = make("div", "features-journey-feature-list");
      tabList.setAttribute("role", "group");
      tabList.setAttribute("aria-label", family.heading);

      family.cards.forEach(card => {
        const tab = make("button", "features-journey-feature-button");
        tab.type = "button";
        tab.id = `features-journey-tab-${featureCounter}`;
        tab.setAttribute("aria-pressed", "false");
        tab.setAttribute("aria-expanded", "false");

        const kicker = make("span", "features-journey-feature-kicker", card.querySelector(".seo-kicker")?.textContent.trim() || "FEATURE");
        const title = make("span", "features-journey-feature-title", card.querySelector("h3")?.textContent.trim() || "Feature");
        const arrow = make("span", "features-journey-feature-arrow", "›");
        arrow.setAttribute("aria-hidden", "true");
        tab.append(kicker, title, arrow);

        if (!card.id) card.id = `features-journey-panel-${featureCounter}`;
        card.classList.add("features-journey-panel");
        card.setAttribute("aria-labelledby", tab.id);
        card.tabIndex = 0;
        card.hidden = true;
        tab.setAttribute("aria-controls", card.id);
        tab.addEventListener("click", () => activateFeature(stageModel, tab));
        if (card.id && card.hasAttribute("id")) anchorTabs.set(card.id, { stage, tab });

        tabList.append(tab);
        panels.append(card);
        tabs.push(tab);
        featureCounter += 1;
      });
      familyBlock.append(tabList);
      menusByFamily.append(familyBlock);
      groupNotes.push(...family.notes);
    });

    menuColumn.append(menusByFamily);

    const detail = make("div", "features-journey-detail");
    const art = make("div", "features-journey-art");
    art.setAttribute("aria-hidden", "true");
    const visual = make("div", "features-journey-visual");
    visual.innerHTML = group.visual;
    const caption = make("p", "features-journey-caption", "Illustrative workflow · not a live product screen");
    art.append(visual, caption);
    detail.append(art, panels);
    panels.setAttribute("aria-live", "polite");

    layout.append(intro, menuColumn, detail);
    stage.append(layout);
    if (groupNotes.length) {
      const footnotes = make("div", "features-journey-footnotes");
      groupNotes.forEach(note => footnotes.append(note));
      stage.append(footnotes);
    }
    journey.append(stage);

    stageModel.panels = Array.from(panels.children);
    stageModels.push(stageModel);
  });

  function activateFeature(stageModel, tab) {
    if (!stageModel || !tab) return;
    const selectedPanelId = tab.getAttribute("aria-controls");
    stageModel.tabs.forEach(button => {
      const selected = button === tab;
      button.setAttribute("aria-pressed", selected ? "true" : "false");
      button.setAttribute("aria-expanded", selected ? "true" : "false");
    });
    stageModel.panels.forEach(panel => { panel.hidden = panel.id !== selectedPanelId; });
  }

  sourceSections[0].before(journey);
  sourceSections.forEach(section => section.remove());
  stageModels.forEach(stageModel => activateFeature(stageModel, stageModel.tabs[0]));

  const targetAnchor = decodeURIComponent(window.location.hash.replace(/^#/, ""));
  const anchoredTab = anchorTabs.get(targetAnchor);
  const anchorStage = anchoredTab?.stage || anchorGroups.get(targetAnchor);
  if (anchorStage) {
    const stageModel = stageModels.find(model => model.stage === anchorStage);
    const tab = anchoredTab?.tab || stageModel?.tabs[0];
    activateFeature(stageModel, tab);
    requestAnimationFrame(() => document.getElementById(targetAnchor)?.scrollIntoView({ block: "start" }));
  }
})();
