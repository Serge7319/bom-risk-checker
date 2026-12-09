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

  const journey = make("section", "features-journey-section features-journey--analyze");
  journey.setAttribute("aria-labelledby", "features-journey-heading");

  const header = make("header", "features-journey-header");
  const eyebrow = make("span", "seo-eyebrow", "FEATURES BY WORKFLOW");
  const heading = make("h2", "", "Explore Cadivor by workflow");
  heading.id = "features-journey-heading";
  const intro = make("p", "", "Choose a workflow stage, then select a capability to see how it fits into your team's review.");
  header.append(eyebrow, heading, intro);

  const layout = make("div", "features-journey-layout");
  const stepNav = make("nav", "features-journey-stepnav");
  stepNav.setAttribute("aria-label", "Workflow stages");
  const stepLabel = make("p", "features-journey-column-label", "WORKFLOW");
  const stepList = make("ol", "features-journey-step-list");
  const menuColumn = make("div", "features-journey-menu-column");
  const detail = make("div", "features-journey-detail");
  const art = make("div", "features-journey-art");
  art.setAttribute("aria-hidden", "true");
  const visual = make("div", "features-journey-visual");
  const caption = make("p", "features-journey-caption", "Illustrative workflow · not a live product screen");
  art.append(visual, caption);
  const panels = make("div", "features-journey-panels");
  const tabsByGroup = [];
  const menusByGroup = [];
  const stepButtons = [];
  const allTabs = [];
  const allPanels = [];
  const legacyAnchorGroups = new Map();
  let featureCounter = 0;

  const createGroupMenu = (group, groupIndex) => {
    const menu = make("div", "features-journey-menu");
    menu.id = "features-journey-menu-" + groupIndex;
    menu.hidden = groupIndex !== 0;

    const menuHeading = make("p", "features-journey-column-label", "FEATURES IN THIS STAGE");
    const summary = make("p", "features-journey-summary", group.summary);
    const familyList = make("div", "features-journey-families");
    const groupTabs = [];

    group.sections.forEach((familyIndex, familyOrder) => {
      const family = families[familyIndex];
      const familyBlock = make("section", "features-journey-family");
      const familyHeading = make("h3", "features-journey-family-heading", family.heading);
      if (family.id) {
        familyHeading.id = family.id;
        legacyAnchorGroups.set(family.id, groupIndex);
      } else {
        familyHeading.id = "features-journey-family-" + groupIndex + "-" + familyOrder;
      }
      familyBlock.append(familyHeading);

      const tabList = make("div", "features-journey-feature-list");
      tabList.setAttribute("role", "tablist");
      tabList.setAttribute("aria-orientation", "vertical");
      tabList.setAttribute("aria-label", family.heading);
      family.cards.forEach(card => {
        const tab = make("button", "features-journey-feature-button");
        tab.type = "button";
        tab.id = "features-journey-tab-" + featureCounter;
        tab.setAttribute("role", "tab");
        tab.setAttribute("aria-selected", "false");
        tab.tabIndex = -1;

        const kickerText = card.querySelector(".seo-kicker")?.textContent.trim() || "FEATURE";
        const titleText = card.querySelector("h3")?.textContent.trim() || "Feature";
        const kicker = make("span", "features-journey-feature-kicker", kickerText);
        const title = make("span", "features-journey-feature-title", titleText);
        const arrow = make("span", "features-journey-feature-arrow", ">");
        arrow.setAttribute("aria-hidden", "true");
        tab.append(kicker, title, arrow);

        if (!card.id) card.id = "features-journey-panel-" + featureCounter;
        card.classList.add("features-journey-panel");
        card.setAttribute("role", "tabpanel");
        card.setAttribute("aria-labelledby", tab.id);
        card.tabIndex = 0;
        card.hidden = true;
        tab.setAttribute("aria-controls", card.id);
        tab.addEventListener("click", () => activateFeature(tab, false));

        tabList.append(tab);
        panels.append(card);
        groupTabs.push(tab);
        allTabs.push(tab);
        allPanels.push(card);
        featureCounter += 1;
      });
      familyBlock.append(tabList);
      familyList.append(familyBlock);

      tabList.addEventListener("keydown", event => {
        const currentIndex = groupTabs.indexOf(event.target.closest('[role="tab"]'));
        if (currentIndex < 0) return;
        const familyTabs = Array.from(tabList.querySelectorAll('[role="tab"]'));
        const activeIndex = familyTabs.indexOf(event.target.closest('[role="tab"]'));
        let nextIndex = activeIndex;
        if (event.key === "ArrowDown" || event.key === "ArrowRight") nextIndex = (activeIndex + 1) % familyTabs.length;
        else if (event.key === "ArrowUp" || event.key === "ArrowLeft") nextIndex = (activeIndex - 1 + familyTabs.length) % familyTabs.length;
        else if (event.key === "Home") nextIndex = 0;
        else if (event.key === "End") nextIndex = familyTabs.length - 1;
        else return;
        event.preventDefault();
        activateFeature(familyTabs[nextIndex], true);
      });
    });

    menu.append(menuHeading, summary, familyList);
    menusByGroup.push(menu);
    tabsByGroup.push(groupTabs);
    return menu;
  };

  groups.forEach((group, index) => {
    const item = make("li", "features-journey-step-item");
    const button = make("button", "features-journey-step-button");
    button.type = "button";
        button.setAttribute("aria-current", index === 0 ? "step" : "false");
    button.setAttribute("aria-controls", "features-journey-menu-" + index);

    const number = make("span", "features-journey-step-number", String(index + 1).padStart(2, "0"));
    const copy = make("span", "features-journey-step-copy");
    const title = make("strong", "", group.label);
    const hint = make("small", "", group.hint);
    const arrow = make("span", "features-journey-step-arrow", ">");
    arrow.setAttribute("aria-hidden", "true");
    copy.append(title, hint);
    button.append(number, copy, arrow);
    button.addEventListener("click", () => activateStep(index, false));
    item.append(button);
    stepList.append(item);
    stepButtons.push(button);
  });

  stepNav.append(stepLabel, stepList);

  groups.forEach((group, index) => createGroupMenu(group, index));
  menuColumn.append(...menusByGroup);
  detail.append(art, panels);
  layout.append(stepNav, menuColumn, detail);

  const footnotesByGroup = groups.map((group, groupIndex) => {
    const groupNotes = group.sections.flatMap(familyIndex => families[familyIndex].notes);
    if (!groupNotes.length) return null;
    const footnote = make("div", "features-journey-footnotes");
    footnote.hidden = groupIndex !== 0;
    groupNotes.forEach(note => footnote.append(note));
    return footnote;
  });
  journey.append(header, layout);
  footnotesByGroup.forEach(footnote => { if (footnote) journey.append(footnote); });

  function activateFeature(tab, moveFocus) {
    const selectedPanelId = tab.getAttribute("aria-controls");
    allTabs.forEach(button => {
      const selected = button === tab;
      button.setAttribute("aria-selected", selected ? "true" : "false");
      button.tabIndex = selected ? 0 : -1;
    });
    allPanels.forEach(panel => { panel.hidden = panel.id !== selectedPanelId; });
    if (moveFocus) tab.focus();
  }

  function activateStep(index, moveFocus) {
    const group = groups[index];
    if (!group) return;
    journey.className = "features-journey-section features-journey--" + group.key;
    stepButtons.forEach((button, buttonIndex) => {
      const selected = buttonIndex === index;
            button.setAttribute("aria-current", selected ? "step" : "false");
    });
    menusByGroup.forEach((menu, menuIndex) => { menu.hidden = menuIndex !== index; });
    footnotesByGroup.forEach((footnote, noteIndex) => { if (footnote) footnote.hidden = noteIndex !== index; });
    visual.innerHTML = group.visual;
    activateFeature(tabsByGroup[index][0], false);
    if (moveFocus) stepButtons[index].focus();
  }

  stepNav.addEventListener("keydown", event => {
    const currentIndex = stepButtons.indexOf(event.target.closest("button"));
    if (currentIndex < 0) return;
    let nextIndex = currentIndex;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") nextIndex = (currentIndex + 1) % stepButtons.length;
    else if (event.key === "ArrowUp" || event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + stepButtons.length) % stepButtons.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = stepButtons.length - 1;
    else return;
    event.preventDefault();
    activateStep(nextIndex, true);
  });

  sourceSections[0].before(journey);
  sourceSections.forEach(section => section.remove());
  activateStep(0, false);

  const targetAnchor = decodeURIComponent(window.location.hash.replace(/^#/, ""));
  if (legacyAnchorGroups.has(targetAnchor)) {
    activateStep(legacyAnchorGroups.get(targetAnchor), false);
    requestAnimationFrame(() => document.getElementById(targetAnchor)?.scrollIntoView({ block: "start" }));
  }
})();