import unittest
import sys
import types
from pathlib import Path
from unittest.mock import Mock, patch

from src.ui.ei_bom_report import (
    EI_TABS,
    bom_catalog_html,
    detailed_risk_report_html,
    engineering_intelligence_html,
    _risk_exposure_markup,
    _detailed_report_analyses,
    _detailed_report_analysis_label,
    _detailed_report_metadata_html,
    _part_rows,
    _format_detailed_report_date,
    _format_snapshot_timestamp,
    _navigate_to_detailed_report_analysis,
)
from tests.evidence_fixtures import live_supplier_part

def _layout_part(
    mpn: str,
    *,
    description: str,
    manufacturer: str,
    lifecycle: str,
    stock: int,
    quantity: int,
    unit_price: float | None = None,
    lead_time_weeks: float | None = None,
    legacy_risk_score: int | None = None,
    legacy_risk_level: str = "",
) -> dict:
    """A source-qualified fixture for report layout assertions, never checkout data."""
    part = live_supplier_part(
        mpn,
        lifecycle=lifecycle,
        stock=stock,
        quantity=quantity,
        unit_price=unit_price,
        lead_time_weeks=lead_time_weeks,
    )
    part.update({
        "description": description,
        "manufacturer": manufacturer,
        "primary_supplier": "Digi-Key",
        "best_source": "Digi-Key",
    })
    if legacy_risk_score is not None:
        part["risk_score"] = legacy_risk_score
    if legacy_risk_level:
        part["risk_level"] = legacy_risk_level
    return part


PARTS = [
    _layout_part(
        "MPN-001", description="32-bit Microcontroller", manufacturer="AlphaSemi",
        lifecycle="Obsolete", stock=0, quantity=5, lead_time_weeks=52,
        legacy_risk_score=92, legacy_risk_level="High",
    ),
    _layout_part(
        "MPN-002", description="Voltage Regulator", manufacturer="BetaChip",
        lifecycle="Active", stock=40, quantity=10, unit_price=1.2,
        lead_time_weeks=26,
        legacy_risk_score=28, legacy_risk_level="Medium",
    ),
]
REPORT_SOURCE = (Path(__file__).resolve().parents[1] / "src" / "ui" / "ei_bom_report.py").read_text(encoding="utf-8")


class EngineeringIntelligenceLayoutTests(unittest.TestCase):
    def test_monitoring_workspace_matches_home_centered_width(self):
        root = Path(__file__).resolve().parents[1]
        css = (root / "src" / "assets" / "css" / "monitoring_home_alignment.css").read_text(
            encoding="utf-8"
        )
        approved_pages = (root / "src" / "ui" / "approved_pages.py").read_text(
            encoding="utf-8"
        )
        home_rule = approved_pages.split(".st-key-approved_home_page{", 1)[1].split("}", 1)[0]
        monitoring_canvas = css.split(
            "/* Monitoring matches Home's centered 1,440px workspace canvas. */",
            1,
        )[1].split("/* Match the larger, card-based Monitoring mockup", 1)[0]
        self.assertIn("max-width:1440px!important", home_rule)
        self.assertIn("max-width: 1440px !important;", monitoring_canvas)
        self.assertIn("margin-left: auto !important;", monitoring_canvas)
        self.assertIn("margin-right: auto !important;", monitoring_canvas)

    def test_shell_reserves_scrollbar_gutter_for_route_consistency(self):
        root = Path(__file__).resolve().parents[1]
        css = (root / "src" / "assets" / "css" / "app_shell.css").read_text(encoding="utf-8")
        self.assertIn("html {\n  scrollbar-gutter: stable;\n}", css)

    def test_medium_risk_action_offers_monitoring_and_alternate_search_separately(self):
        action = REPORT_SOURCE.split("def _alternative_action_link(", 1)[1].split(
            "def ", 1
        )[0]
        self.assertIn('internal_app_href(\n        "Monitoring"', action)
        self.assertIn("Monitor this part</a>", action)
        self.assertIn("Find alternatives</a>", action)
        self.assertIn('monitor_focus="active"', action)
        self.assertIn('monitor_view="components"', action)
        self.assertIn('mpn=mpn', action)

    def test_detailed_risk_exposure_summary_uses_recorded_cost_and_lead_time(self):
        part = live_supplier_part(
            "LM358N", lifecycle="Obsolete", stock=0, quantity=10,
            unit_price=2.0, lead_time_weeks=62, sources=("Mouser", "DigiKey"),
        )
        markup = _risk_exposure_markup([part])
        self.assertIn("USD 20.00", markup)
        self.assertIn("62 weeks — LM358N (Mouser)", markup)
        self.assertIn("not a project-delay forecast", markup)
        self.assertIn("not inventory value or committed spend", markup)

    def test_report_sections_use_one_stateful_selection_widget(self):
        self.assertIn("st.tabs(", REPORT_SOURCE)
        self.assertIn('key=tab_state_key', REPORT_SOURCE)
        self.assertIn('on_change="rerun"', REPORT_SOURCE)
        self.assertNotIn("st.segmented_control(", REPORT_SOURCE)
        self.assertNotIn('key=f"ei_tab_{slug}"', REPORT_SOURCE)

    def test_report_styles_and_downloads_do_not_add_blank_space_or_full_reruns(self):
        self.assertIn("st.html(report_styles())", REPORT_SOURCE)
        self.assertIn("@_fragment_render\ndef render_engineering_intelligence_report", REPORT_SOURCE)
        self.assertEqual(REPORT_SOURCE.count('on_click="ignore"'), 2)

    def test_detailed_report_selector_lists_saved_boms_with_run_context(self):
        saved = [
            {
                "id": "analysis-1",
                "project_name": "Motor controller",
                "filename": "controller.csv",
                "created_at": "2026-10-13T09:30:00+00:00",
            },
            {
                "id": "analysis-2",
                "project_name": "Sensor board",
                "filename": "sensors.csv",
                "created_at": "2026-10-12T15:15:00+00:00",
            },
        ]
        options = _detailed_report_analyses(saved[1:], saved[0])

        self.assertEqual([row["id"] for row in options], ["analysis-2", "analysis-1"])
        self.assertEqual(_detailed_report_analysis_label(options[0]), "Sensor board")
        self.assertEqual(
            _detailed_report_analysis_label({
                "project_name": "Project_099 — Cadivor BOM Rev2",
                "filename": "Cadivor_BOM_Stress_Test.csv",
                "created_at": "2026-10-11T12:33:00+00:00",
            }),
            "Project_099 — Cadivor BOM Rev2",
        )
        self.assertEqual(
            _format_detailed_report_date("2026-10-11T12:33:00+00:00"),
            "October 11, 2026",
        )
        context = _detailed_report_metadata_html(
            bom_name="Project_099 — Cadivor BOM Rev2",
            source_filename="Cadivor_BOM_Stress_Test.csv",
            part_count=6,
            analyzed_on="2026-10-11T12:33:00+00:00",
        )
        self.assertIn("Cadivor_BOM_Stress_Test.csv", context)
        self.assertIn("October 11, 2026", context)
        self.assertNotIn("2026-10-11T12:33", context)

    def test_open_detailed_risk_report_is_a_visible_primary_button(self):
        self.assertIn('key=f"ei_open_detailed_risk_{analysis_id or \'saved\'}"', REPORT_SOURCE)
        self.assertIn('type="primary"', REPORT_SOURCE)
        self.assertIn(".st-key-cv_ei_detailed_report_action", REPORT_SOURCE)

    def test_report_renderer_has_saved_bom_selector_and_route_switch(self):
        renderer = REPORT_SOURCE.split("def render_engineering_intelligence_report", 1)[1]
        detailed = renderer.split(
            'if st.session_state.get("cadivor_show_detailed_risk"):',
            1,
        )[1]
        self.assertIn('st.selectbox(', detailed)
        self.assertIn('selector_col, _ = st.columns([1, 2]', detailed)
        self.assertIn('"Project / BOM"', detailed)
        self.assertIn('max-width:480px!important', REPORT_SOURCE)
        self.assertIn("on_change=_navigate_to_detailed_report_analysis", detailed)
        page_source = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "pages"
            / "analysis_detail.py"
        ).read_text(encoding="utf-8")
        self.assertIn("_load_saved_analysis_report_options(", page_source)
        self.assertIn("saved_analyses=saved_report_analyses", page_source)

    def test_detailed_report_selection_forces_full_data_reload(self):
        session = {
            "ei_report_choice": "analysis-new",
            "cadivor_show_detailed_risk": False,
        }
        fake_streamlit = types.SimpleNamespace(
            session_state=session,
            rerun=Mock(),
        )
        fake_navigation = types.SimpleNamespace(
            navigate_to=Mock(),
            request_main_scroll_reset=Mock(),
        )
        with patch.dict(
            sys.modules,
            {
                "streamlit": fake_streamlit,
                "src.ui.navigation": fake_navigation,
            },
        ):
            _navigate_to_detailed_report_analysis("analysis-old", "ei_report_choice")

        fake_navigation.navigate_to.assert_called_once_with(
            "Analysis Details",
            analysis_id="analysis-new",
            analysis_tab="Engineering Intelligence",
            _rerun=False,
            arm_opening=False,
        )
        fake_navigation.request_main_scroll_reset.assert_called_once_with()
        fake_streamlit.rerun.assert_called_once_with()
        self.assertTrue(session["cadivor_show_detailed_risk"])
        self.assertNotIn("ei_report_choice", session)

    def test_confirmed_zero_stock_recalculates_risk_from_exact_supplier_evidence(self):
        part = live_supplier_part(
            "TEST-ONLY-TPS5430DDAR", lifecycle="Obsolete", stock=0, quantity=1,
        )
        part.update({
            "risk_score": 50,
            "risk_level": "Medium",
            "lead_time_weeks": 13,
        })

        row = _part_rows([part])[0]
        html = engineering_intelligence_html(
            bom_name="Synthetic QA BOM",
            part_count=1,
            tab="BOM Risk",
            parts=[part],
        )

        self.assertEqual(row["level"], "High")
        self.assertEqual(row["score"], 100)
        self.assertEqual(row["score_display"], "100")
        self.assertIn("Engineering review required", html)
        self.assertNotIn("No high-risk components found", html)

    def test_unconfirmed_legacy_zero_stock_does_not_elevate_report_risk(self):
        part = {
            "mpn": "TEST-ONLY-LEGACY-PART",
            "risk_score": 50,
            "risk_level": "Medium",
            "stock_available": 0,
            "supplier_count": 2,
        }

        row = _part_rows([part])[0]

        self.assertEqual(row["level"], "Needs verification")
        self.assertIsNone(row["score"])

    def test_bom_risk_puts_summary_and_snapshot_before_component_findings(self):
        report = engineering_intelligence_html(
            bom_name="Synthetic BOM",
            part_count=2,
            tab="BOM Risk",
            parts=PARTS,
            health_score=72,
        )

        self.assertLess(
            report.index("Engineering review required"),
            report.index("Review these components first"),
        )
        self.assertLess(
            report.index("Health"),
            report.index("Review these components first"),
        )

        renderer = REPORT_SOURCE.split(
            "with tab_panels[EI_TABS.index(tab)]:",
            1,
        )[1].split(
            'with st.container(key="cv_ei_detailed_report_action"):',
            1,
        )[0]
        self.assertLess(
            renderer.index("engineering_intelligence_html("),
            renderer.index('with st.container(key="ei_refresh_saved_analysis", border=True):'),
        )

    def test_bom_risk_uses_the_approved_review_structure(self):
        html = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="BOM Risk",
            parts=PARTS,
            health_score=72,
        )
        self.assertIn("Engineering Intelligence", html)
        self.assertIn("Engineering review required", html)
        self.assertIn("Review these components first", html)
        self.assertIn("MPN-001", html)
        self.assertIn("72/100", html)
        self.assertIn("cv-part-photo__image", html)
        self.assertNotIn("Supply & Availability", html)

    def test_supply_and_alternatives_keep_the_same_report_family(self):
        supply = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="Supply & Availability",
            parts=PARTS,
        )
        alternatives = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="Alternatives",
            parts=PARTS,
            alternatives=[{"original_mpn": "MPN-001", "alternative_mpn": "MPN-901"}],
        )
        self.assertIn("Supply and availability", supply)
        self.assertIn("Digi-Key", supply)
        self.assertIn("cv-part-photo__image", supply)
        self.assertIn("MPN-901", alternatives)
        self.assertIn("cv-part-photo", alternatives)
        empty = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="Alternatives",
            parts=PARTS,
            alternatives=[],
        )
        self.assertIn(
            "No approved alternative is recorded for this BOM yet.",
            empty,
        )
        self.assertNotIn("cv-part-photo", empty)
        self.assertIn("BOM Risk", EI_TABS)
        self.assertIn("Supply & Availability", EI_TABS)
        self.assertIn("Alternatives", EI_TABS)

    def test_saved_approvals_are_visible_in_bom_risk_and_alternatives_tabs(self):
        approved = [{
            "original_part": "MPN-001",
            "alternative_part": "MPN-901",
            "decision": "Approved",
            "project_name": "Sample BOM",
            "engineer_name": "A. Engineer",
            "engineering_note": "Package and pinout reviewed",
            "source_snapshot": {
                "selected_alternative": {
                    "Manufacturer": "AlphaSemi",
                    "Description": "Replacement controller",
                    "Package": "52-LCC",
                    "Lifecycle": "Active",
                    "Stock": 1200,
                    "Unit Price": 1.25,
                }
            },
            "comparison_snapshot": {
                "compatibility_review": {
                    "summary": "Package and pin count match; electrical review still required",
                    "source_package": "52-LCC",
                    "candidate_package": "52-LCC",
                    "source_pin_count": 52,
                    "candidate_pin_count": 52,
                }
            },
        }]
        risk = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="BOM Risk",
            parts=PARTS,
            approved_alternatives=approved,
        )
        self.assertIn("Alternative approved: MPN-901", risk)
        self.assertIn("Mitigated", risk)
        self.assertIn("Original BOM risk: High", risk)
        self.assertIn("score 100/100", risk)
        self.assertIn("MPN-901", risk)
        self.assertIn("Approved alternatives</span><strong>1</strong>", risk)
        alternatives = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="Alternatives",
            parts=PARTS,
            alternatives=[
                {"original_mpn": "MPN-001", "alternative_mpn": "MPN-901"},
                {"original_mpn": "MPN-001", "alternative_mpn": "MPN-902"},
            ],
            approved_alternatives=approved,
        )
        self.assertIn("Approved alternatives", alternatives)
        self.assertIn("MPN-901", alternatives)
        self.assertIn("MPN-902", alternatives)
        self.assertNotIn("MPN-901", alternatives.split("Other saved candidates", 1)[1])
        self.assertIn("A. Engineer", alternatives)
        self.assertIn("Package: 52-LCC", alternatives)
        self.assertIn("Lifecycle: Active", alternatives)
        self.assertIn("Pin count: 52", alternatives)
        self.assertIn("Saved replacement details", alternatives)

    def test_report_banner_and_open_review_count_drop_after_approval(self):
        approved = [{
            "original_part": "MPN-001",
            "alternative_part": "MPN-901",
            "decision": "Approved",
            "project_name": "Sample BOM",
        }]
        report = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="BOM Risk",
            parts=[PARTS[0]],
            approved_alternatives=approved,
        )
        self.assertIn("Approved mitigation recorded", report)
        self.assertIn("Needs review</span><strong>0</strong>", report)

    def test_unverified_approved_alternative_does_not_mark_risk_as_mitigated(self):
        report = engineering_intelligence_html(
            bom_name="Unverified BOM",
            part_count=1,
            tab="BOM Risk",
            parts=[{"mpn": "TEST-PART", "risk_score": 90, "risk_level": "High"}],
            health_score=90,
            approved_alternatives=[{
                "original_part": "TEST-PART",
                "alternative_part": "TEST-ALT",
                "decision": "Approved",
            }],
        )

        self.assertIn("Health</span><strong>Not calculated", report)
        self.assertIn("Decision recorded", report)
        self.assertIn("Original BOM risk: Needs verification", report)
        self.assertNotIn("Mitigated", report)

    def test_saved_analysis_timestamp_is_human_readable_and_utc(self):
        self.assertEqual(
            _format_snapshot_timestamp("2026-10-11T12:33:00+00:00"),
            "October 11, 2026 at 12:33 PM UTC",
        )

    def test_saved_replacement_decisions_survive_reanalysis_and_return_to_report(self):
        root = Path(__file__).resolve().parents[1]
        report_source = (root / "src" / "pages" / "analysis_detail.py").read_text()
        runtime_source = (root / "src" / "authenticated_runtime.py").read_text()
        finder_source = (root / "src" / "ui" / "approved_pages.py").read_text()
        navigation_source = (root / "src" / "ui" / "navigation.py").read_text()

        self.assertIn("project_name=report_project_name", report_source)
        self.assertIn('query = query.eq("project_name", str(project_name).strip())', runtime_source)
        self.assertIn("def _navigate_back_to_bom_review", finder_source)
        self.assertIn('"cadivor_approved_alternatives_flash"', finder_source)

    def test_engineering_intelligence_page_explains_selected_tab_and_refresh_action(self):
        source = (Path(__file__).resolve().parents[1] / "src" / "ui" / "ei_bom_report.py").read_text()
        self.assertIn("st.tabs(", source)
        self.assertIn('on_change="rerun"', source)
        self.assertNotIn("st.segmented_control(", source)
        self.assertNotIn("cv-ei-tab-indicator-track", source)
        self.assertNotIn("_ei_tab_indicator_html", source)
        self.assertNotIn("cv-ei-selected-tab", source)
        self.assertIn("Open BOM to rerun", source)
        self.assertIn("saved_bom_action=\"open\"", source)
        self.assertIn("Cadivor does not poll suppliers while the report is open", source)
        self.assertIn("Approved replacement decisions are saved separately", source)

    def test_selected_tab_uses_native_indicator_and_right_aligned_tablist(self):
        source = (Path(__file__).resolve().parents[1] / "src" / "ui" / "ei_bom_report.py").read_text()
        self.assertIn("st.tabs(", source)
        self.assertIn('on_change="rerun"', source)
        self.assertIn('[role="tablist"]', source)
        self.assertIn("justify-content:flex-end!important", source)
        self.assertNotIn("st.segmented_control(", source)
        self.assertNotIn("cv-ei-tab-indicator-track", source)

    def test_tables_use_catalog_photos_and_the_same_placeholder(self):
        catalog = "https://media.digikey.com/Photos/Texas%20Instruments/LM358.jpg"
        parts = [dict(PARTS[0], image_url=catalog), PARTS[1]]
        html = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="Lifecycle",
            parts=parts,
        )
        self.assertIn(f'src="{catalog}"', html)
        self.assertIn("Product photo for MPN-001", html)
        self.assertIn("Representative component image; actual part may vary", html)
        self.assertNotIn("Product photo for MPN-002", html)
        self.assertIn('data-illustration="ic"', html)
        self.assertNotIn("https://example.test", html)

    def test_detailed_risk_report_expands_the_selected_part(self):
        html = detailed_risk_report_html(
            bom_name="Sample BOM",
            analyzed_on="Apr 26, 2025",
            parts=PARTS,
            expanded_mpn="MPN-001",
        )
        self.assertIn("Detailed Risk Report", html)
        self.assertIn("Risk drivers", html)
        self.assertIn("Recommended action", html)
        self.assertIn("MPN-001", html)

    def test_review_alternative_actions_are_separate_and_prefilled(self):
        report = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="BOM Risk",
            parts=PARTS,
            analysis_id="analysis-1",
        )
        self.assertIn(">Find alternatives</a>", report)
        self.assertIn(">Monitor this part</a>", report)
        self.assertIn("monitor_focus=active", report)
        self.assertIn("monitor_view=components", report)
        self.assertIn("page=Alternative%20Finder", report)
        self.assertIn("original_part=MPN-001", report)
        self.assertIn("analysis_id=analysis-1", report)
        self.assertRegex(report, r"prefill_id=[a-f0-9]{32}")
        again = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="BOM Risk",
            parts=PARTS,
            analysis_id="analysis-1",
        )
        first_token = __import__("re").search(r"prefill_id=([a-f0-9]{32})", report).group(1)
        next_token = __import__("re").search(r"prefill_id=([a-f0-9]{32})", again).group(1)
        self.assertNotEqual(first_token, next_token)

    def test_review_alternative_handoff_prefills_the_clicked_part(self):
        import streamlit as st
        from src.alternative_finder_state import (
            get_alternative_finder_original_part_input_config,
        )
        from src.ui.navigation import (
            apply_alternative_finder_prefill,
            consume_alternative_finder_context,
        )

        st.session_state.clear()
        st.session_state["alternative_finder_nav_consumed_token"] = "analysis-1::MPN001"
        query = {
            "original_part": "MPN-001",
            "analysis_id": "analysis-1",
            "prefill_id": "fresh-click-id",
            "manufacturer": "AlphaSemi",
        }
        context = consume_alternative_finder_context(
            lambda key, default="": query.get(key, default)
        )
        apply_alternative_finder_prefill(context or {})
        widget_key, initial_value = get_alternative_finder_original_part_input_config(
            st.session_state
        )
        self.assertNotEqual(widget_key, "alternative_original_part")
        self.assertEqual(initial_value, "MPN-001")
        self.assertEqual(st.session_state[widget_key], "MPN-001")
        self.assertTrue(st.session_state["alternative_prefill_search_pending"])
        self.assertEqual(st.session_state["alternative_original_manufacturer"], "AlphaSemi")
        runtime = Path("src/authenticated_runtime.py").read_text(encoding="utf-8")
        self.assertIn("key=original_part_widget_key", runtime)
        self.assertIn('st.session_state.pop("alternative_prefill_search_pending", False)', runtime)
        self.assertIn("st.session_state.get(original_part_widget_key)", runtime)

    def test_reclicking_same_part_gets_a_fresh_prefilled_input(self):
        import streamlit as st
        from src.alternative_finder_state import (
            get_alternative_finder_original_part_input_config,
            init_alternative_finder_state,
            rearm_alternative_finder_navigation,
        )
        from src.ui.navigation import (
            apply_alternative_finder_prefill,
            build_alternative_finder_context,
        )

        state = st.session_state
        state.clear()
        init_alternative_finder_state(state)
        first = build_alternative_finder_context(
            mpn="MCP2551-I/SN",
            manufacturer="Microchip",
            analysis_id="analysis-1",
            prefill_id="first-click",
        )
        apply_alternative_finder_prefill(first)
        first_key, first_value = get_alternative_finder_original_part_input_config(state)
        self.assertEqual(first_value, "MCP2551-I/SN")
        state[first_key] = "STALE-EDIT"
        state["alternative_finder_result"] = {
            "status": "completed",
            "entered_mpn": "MCP2551-I/SN",
        }

        rearm_alternative_finder_navigation(state)
        second = build_alternative_finder_context(
            mpn="MCP2551-I/SN",
            manufacturer="Microchip",
            analysis_id="analysis-1",
            prefill_id="second-click",
        )
        apply_alternative_finder_prefill(second)
        second_key, second_value = get_alternative_finder_original_part_input_config(state)

        self.assertNotEqual(first_key, second_key)
        self.assertEqual(second_value, "MCP2551-I/SN")
        self.assertEqual(state[second_key], "MCP2551-I/SN")
        self.assertEqual(state["alternative_finder_result"]["status"], "completed")
        self.assertNotIn("alternative_prefill_search_pending", state)

    def test_bom_risk_clear_state_does_not_show_engineering_review_warning(self):
        from src.ui.ei_bom_report import engineering_intelligence_html

        html = engineering_intelligence_html(
            bom_name="Healthy BOM",
            part_count=1,
            tab="BOM Risk",
            parts=[live_supplier_part("R-1", lifecycle="Active", stock=100, quantity=1)],
        )
        self.assertIn("No high-risk components found", html)
        self.assertNotIn("Engineering review required", html)
        self.assertIn("Not calculated", html)

    def test_unmatched_parts_are_not_reported_as_low_or_zero_stock(self):
        parts = [
            {
                "mpn": "RES-10K",
                "risk_level": "Medium",
                "risk_score": 50,
                "supplier_count": 3,
                "stock_available": 0,
                "stock_data_sources": ["Newark"],
                "sources": ["Newark"],
            },
            {
                "mpn": "CAP-10U",
                "risk_level": "Needs verification",
                "risk_score": 0,
                "supplier_count": 0,
                "stock_available": 0,
                "supplier_coverage": "No configured supplier returned a matching part record.",
            },
        ]
        html = engineering_intelligence_html(
            bom_name="Sample BOM",
            part_count=2,
            tab="BOM Risk",
            parts=parts,
            health_score=0,
        )

        self.assertIn("Supplier evidence incomplete", html)
        self.assertIn("0/2", html)
        self.assertIn("Needs review</span><strong>2</strong>", html)
        self.assertIn("No-stock parts</span><strong>0</strong>", html)
        self.assertIn("Single-source</span><strong>0</strong>", html)
        self.assertNotIn("No high-risk components found", html)
        self.assertIn("Verify component data", html)
        self.assertIn("No configured distributor returned a matching record", html)
        self.assertIn("data-illustration=\"capacitor\"", html)
        self.assertIn("Not calculated", html)
        self.assertNotIn("0/100", html)

    def test_engineering_intelligence_tabs_commit_before_the_page_rerun(self):
        source = Path("src/ui/ei_bom_report.py").read_text(encoding="utf-8")
        renderer = source.split("def render_engineering_intelligence_report", 1)[1]
        tabs = renderer.split("if st.session_state.get(\"cadivor_show_detailed_risk\"):", 1)[0]
        self.assertIn("st.tabs(", tabs)
        self.assertIn("key=tab_state_key", tabs)
        self.assertIn('on_change="rerun"', tabs)
        self.assertNotIn("st.segmented_control(", tabs)
        self.assertIn("with tab_panels[EI_TABS.index(tab)]:", renderer)
        self.assertNotIn("st.rerun()", tabs)

    def test_detailed_risk_rows_keep_package_for_the_correct_fallback_photo(self):
        from src.part_images import part_image_markup, part_image_source
        from src.ui.ei_bom_report import _part_rows

        row = _part_rows(
            [{
                "mpn": "CAP-TH",
                "description": "Radial through-hole capacitor",
                "category": "Capacitor",
                "package": "Radial through-hole",
            }]
        )[0]
        self.assertEqual(row["package"], "Radial through-hole")
        expected = part_image_source(
            "",
            "CAP-TH",
            category="Capacitor",
            part={"category": "Capacitor", "package": "Radial through-hole"},
        )
        self.assertIn(f'src="{expected}"', part_image_markup("", "CAP-TH", part=row))

    def test_new_contextual_click_is_not_blocked_by_an_old_consumed_mpn(self):
        from src.alternative_finder_state import should_apply_alternative_finder_prefill

        state = {"alternative_finder_nav_consumed_token": "analysis-1::MPN001"}
        self.assertTrue(
            should_apply_alternative_finder_prefill(
                state,
                mpn="MPN-001",
                analysis_id="analysis-1",
                navigation_id="new-click-identifier",
            )
        )

    def test_saved_markup_is_not_shown_as_a_component_description(self):
        from src.ui.ei_bom_report import _description_text

        markup = (
            "<p>Manufacturer AlphaSemi</p><p>Best source Digi-Key</p>"
            "<p>Lifecycle Obsolete</p>"
        )
        escaped = markup.replace("<", "&lt;").replace(">", "&gt;")
        deeply_escaped = markup
        for _ in range(8):
            deeply_escaped = (
                deeply_escaped.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
        self.assertEqual(_description_text(deeply_escaped), "")
        descriptions = (markup, escaped, escaped.replace("&", "&amp;"), deeply_escaped)
        for description in descriptions:
            with self.subTest(description=description[:20]):
                report = detailed_risk_report_html(
                    bom_name="Sample BOM",
                    analyzed_on="Apr 26, 2025",
                    parts=[dict(PARTS[0], description=description)],
                    expanded_mpn="MPN-001",
                )
                self.assertNotIn("<p>Manufacturer AlphaSemi</p><p>Best source Digi-Key", report)
                self.assertNotIn("Manufacturer AlphaSemi Best source Digi-Key Lifecycle Obsolete", report)

    def test_expanded_detailed_risk_markup_is_dedented_html(self):
        from src.ui.ei_bom_report import _detailed_risk_expanded_markup, _part_rows

        row = _part_rows([PARTS[0]])[0]
        markup = _detailed_risk_expanded_markup(
            row,
            reasons="<li>No stock at approved suppliers</li>",
            alternative_link="<a href=\"/alternatives\">Review alternative parts</a>",
        )
        self.assertTrue(markup.startswith('<div class="cv-risk-detail"'))
        self.assertIn("<p><strong>Manufacturer</strong>", markup)
        self.assertNotRegex(markup, r"(?m)^ {4,}<p><strong>")

    def test_detailed_risk_image_and_open_row_styles_are_subtle(self):
        report_source = (Path(__file__).resolve().parents[1] / "src" / "ui" / "ei_bom_report.py").read_text()
        core_source = (Path(__file__).resolve().parents[1] / "src" / "ui" / "core_premium_ui.py").read_text()
        self.assertIn(".st-key-ei_report_workspace .cv-part-photo { border-radius:8px!important; }", report_source)
        self.assertIn('background:#f8fafc !important;border-left:0 !important;border-radius:12px !important', core_source)
        self.assertNotIn('border-left:3px solid #2563eb !important', core_source)

    def test_detailed_risk_starts_collapsed_until_a_part_is_selected(self):
        report = detailed_risk_report_html(
            bom_name="Sample BOM",
            analyzed_on="Apr 26, 2025",
            parts=PARTS,
        )
        self.assertNotIn("cv-risk-detail", report)
        selected = detailed_risk_report_html(
            bom_name="Sample BOM",
            analyzed_on="Apr 26, 2025",
            parts=PARTS,
            expanded_mpn="MPN-001",
        )
        self.assertIn("cv-risk-detail", selected)

    def test_cost_insights_does_not_treat_a_zero_price_as_money(self):
        parts = [
            {
                "mpn": "MAX32625ITK+",
                "manufacturer": "Analog Devices",
                "risk_level": "High",
                "risk_reasons": "Lifecycle and single-source exposure require a replacement review.",
                "unit_price": 0.0,
                "stock_available": 0,
            },
            dict(
                live_supplier_part(
                    "TPS54331D", lifecycle="Active", stock=1200,
                    quantity=10, unit_price=1.2, sources=("DigiKey",),
                ),
                manufacturer="Texas Instruments",
                product_url="https://www.digikey.com/en/products/detail/ti/TPS54331D/1",
            ),
        ]
        html = engineering_intelligence_html(
            bom_name="Industrial Controller BOM",
            part_count=2,
            tab="Cost Insights",
            parts=parts,
        )
        self.assertIn("Not recorded", html)
        # Ignore fractional timestamps in supplier evidence.
        self.assertNotRegex(html, r"\bUSD\s+0(?:\.0+)?\b")
        self.assertNotIn("$0.00", html)
        self.assertNotIn(">Best source<", html)
        self.assertIn("Saved distributor offer(s)", html)
        self.assertIn("DigiKey", html)
        self.assertIn("USD 1.2", html)
        self.assertIn("USD 12", html)
        self.assertIn("https://www.digikey.com/en/products/detail/ti/TPS54331D/1", html)
        self.assertIn("One saved offer", html)
        self.assertNotIn("Not labeled best", html)
        self.assertNotIn("Lifecycle and single-source exposure require a replacement review.", html)
        self.assertIn("Not calculated", html)
        self.assertIn("Re-run the BOM analysis", html)

    def test_bom_catalog_is_a_list_not_an_intelligence_report(self):
        html = bom_catalog_html(
            [
                {
                    "project_name": "Orion Controller",
                    "filename": "orion_controller_revB.xlsx",
                    "total_parts": 124,
                    "health_score": 90,
                    "high_risk_count": 2,
                    "updated_label": "Aug 26, 2024",
                }
            ]
        )
        self.assertIn("BOMs", html)
        self.assertIn("Orion Controller", html)
        self.assertIn("Healthy", html)
        self.assertNotIn("Engineering review required", html)


    def test_detailed_risk_table_header_is_attached_to_a_shared_table_frame(self):
        source = Path("src/ui/ei_bom_report.py").read_text(encoding="utf-8")
        self.assertIn('with st.container(key="cv_detailed_risk_table"):', source)
        self.assertIn('with st.container(key="cv_detailed_risk_table_header"):', source)
        self.assertIn("border:1px solid #cbd8e8", source)
        self.assertIn("background:#f7f9fc;border-bottom:1px solid #dce4ef", source)
        self.assertNotIn(
            ".cv-risk-grid-head { background:#f1f5f9;border:1px solid #e2e8f0",
            source,
        )

    def test_detailed_risk_row_separators_have_clear_contrast(self):
        source = Path("src/ui/ei_bom_report.py").read_text(encoding="utf-8")
        self.assertIn(".cv-risk-row { border-top:1px solid #e5ebf3", source)
        self.assertIn("class='cv-risk-row-separator'", source)
        self.assertIn(".cv-risk-row-separator { display:block", source)
        self.assertIn("background:#d5dfeb!important", source)
        self.assertIn("if index < len(visible_rows) - 1:", source)


    def test_refresh_copy_and_action_share_one_card_without_overflowing_columns(self):
        refresh_start = REPORT_SOURCE.index(
            'with st.container(key="ei_refresh_saved_analysis", border=True):'
        )
        report_start = REPORT_SOURCE.index(
            'with st.container(key="cv_ei_detailed_report_action"):',
            refresh_start,
        )
        refresh_card = REPORT_SOURCE[refresh_start:report_start]

        self.assertIn("Refresh supplier data", refresh_card)
        self.assertIn("st.caption(", refresh_card)
        self.assertIn("Open BOM to rerun", refresh_card)
        self.assertIn("use_container_width=False", refresh_card)
        self.assertNotIn("st.columns(", refresh_card)
        self.assertNotIn("cv-ei-refresh-card", refresh_card)


if __name__ == "__main__":
    unittest.main()
