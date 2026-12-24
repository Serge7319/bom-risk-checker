import sys
import types
import unittest
from unittest import mock


sys.modules.setdefault("requests", types.SimpleNamespace())

from src import datasheet_comparison
from src.datasheet_comparison import (
    build_recommendation_score_breakdown,
    build_datasheet_comparison,
    build_datasheet_review_evidence,
    build_pdf_field_evidence,
    compare_datasheet_dimension_evidence,
    extract_datasheet_text,
    extract_datasheet_dimension_evidence,
    infer_component_family,
    normalize_mounting_style,
)
from src.plans import get_plan


class DatasheetComparisonTests(unittest.TestCase):
    def test_atf16v8b_speed_grade_uses_matching_tpd_columns_and_conditions(self):
        pdf = {"pages": [{
            "page": 5,
            "document": "Microchip ATF16V8B datasheet",
            "text": (
                "DC and AC Operating Conditions\n"
                "Operating Temperature Ambient Industrial -40oC to +85oC\n"
                "Power Supply VCC Industrial 5.0V ±10%\n"
                "AC Characteristics\n"
                "Symbol Parameter Condition -10 Min Max -15 Min Max Units\n"
                "tPD Input or Feedback to Non-Registered Output 8 outputs switching "
                "3 10 3 15 ns\n"
                "Timing measurement reference is 1.5V. Input AC driving levels are "
                "0.0V 3.0V, unless otherwise specified."
            ),
        }]}
        rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(
                pdf,
                pdf,
                "FPGA / CPLD",
                original_mpn="ATF16V8B-15JU",
                candidate_mpn="ATF16V8B-10JU",
            )
        }
        row = rows["max_propagation_delay"]
        self.assertIn("Maximum 15 ns", row["Original PDF value"])
        self.assertIn("Maximum 10 ns", row["Candidate PDF value"])
        self.assertEqual(row["Status"], "Different")
        condition_a = datasheet_comparison.extract_test_condition(row["Original PDF value"])
        condition_b = datasheet_comparison.extract_test_condition(row["Candidate PDF value"])
        self.assertEqual(condition_a, condition_b)
        self.assertIn("8 outputs switching", condition_a)
        self.assertIn("VCC=5.0V ±10%", condition_a)
        self.assertIn("-40°C to +85°C", condition_a)
        self.assertIn("timing reference=1.5V", condition_a)

    def test_pal_extraction_keeps_ocr_temperature_sign_and_rejects_prose_as_resources(self):
        pdf = {"pages": [{
            "page": 4,
            "text": (
                "Operating Temperature (Ambient) -40oC to +85oC\n"
                "VCC Power Supply 5.0V ±10%\n"
                "ATF16V8B Device Family\n"
                "Macrocells can be configured as a registered output, combinatorial I/O, "
                "combinatorial output, or dedicated input.\n"
                "Ground During Programming -2.0V to +14.0V (1)\n"
            ),
        }]}
        rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(pdf, {}, "FPGA / CPLD")
        }
        self.assertEqual(
            rows["temperature_range"]["Original PDF value"],
            "-40°C to +85°C",
        )
        self.assertEqual(rows["voltage_range"]["Original PDF value"], "5.0V ±10%")
        self.assertEqual(rows["architecture"]["Original PDF value"], "ATF16V8B")
        self.assertEqual(rows["logic_resources"]["Original PDF value"], "Not found")
        self.assertEqual(rows["pinout"]["Original PDF value"], "Not found")

    def test_pal_logic_resource_count_requires_a_numeric_value_next_to_resource_label(self):
        pdf = {"pages": [{
            "page": 2,
            "text": "Number of Macrocells: 8",
        }]}
        rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(pdf, {}, "FPGA / CPLD")
        }
        self.assertEqual(rows["logic_resources"]["Original PDF value"], "8")

    def test_capacitor_comparison_is_family_aware_and_marks_differences(self):
        original = {
            "description": "0.1 uF 50V X7R Ceramic Capacitor",
            "package": "0603",
            "capacitance": "0.1 uF",
            "rated_voltage": "50V",
            "dielectric": "X7R",
        }
        candidate = {
            "package": "0603",
            "capacitance": "0.1 uF",
            "rated_voltage": "25V",
            "dielectric": "X7R",
        }
        result = build_datasheet_comparison(original, candidate)
        statuses = {row["Attribute"]: row["Status"] for row in result["rows"]}
        self.assertEqual(result["family"], "Capacitor")
        # Catalog-only numeric agreement is listing agreement, not Compatible Match.
        self.assertEqual(statuses["Capacitance"], "Listing agreement")
        self.assertEqual(statuses["Rated voltage"], "Different")

    def test_transistor_and_inductor_get_different_engineering_checks(self):
        transistor = infer_component_family({"description": "N-Channel MOSFET 60V"})
        inductor = infer_component_family({"description": "Power Inductor 10 uH"})
        self.assertEqual(transistor, "MOSFET")
        self.assertEqual(inductor, "Inductor")

    def test_missing_data_is_never_reported_as_a_match(self):
        result = build_datasheet_comparison(
            {"description": "Resistor", "package": "0603"},
            {"package": "0603"},
        )
        self.assertGreater(result["counts"]["Needs data"], 0)
        self.assertEqual(result["counts"]["Different"], 0)

    def test_pdf_evidence_includes_page_citations(self):
        original_pdf = {"pages": [{"page": 2, "text": "Capacitance: 0.1 uF\nRated Voltage: 50V"}]}
        candidate_pdf = {"pages": [{"page": 4, "text": "Capacitance: 0.1 uF\nRated Voltage: 25V"}]}
        rows = build_pdf_field_evidence(original_pdf, candidate_pdf, "Capacitor")
        values = {row["Attribute"]: row for row in rows}
        self.assertEqual(values["Capacitance"]["Status"], "Match")
        self.assertEqual(values["Rated voltage"]["Status"], "Different")
        self.assertEqual(values["Rated voltage"]["Source pages"], "p. 2 / p. 4")

    def test_passive_pdf_extraction_skips_neighboring_tokens_and_uses_wrapped_values(self):
        capacitor_pdf = {
            "pages": [{
                "page": 1,
                "text": (
                    "GRM188R71C104KA01D\n"
                    "(6) Capacitance\n"
                    "0.1 µF\n"
                    "0.1 µF Tolerance\n"
                    "±10%\n"
                    "High Dielectric\n"
                    "X7R\n"
                    "Temperature coefficient is (-25°C to +85°C) at each specified temp. stage\n"
                ),
            }],
        }
        capacitor_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                capacitor_pdf, {}, "Capacitor", original_mpn="GRM188R71C104KA01D"
            )
        }

        self.assertEqual(capacitor_rows["capacitance"]["Original PDF value"], "0.1 µF")
        self.assertEqual(capacitor_rows["tolerance"]["Original PDF value"], "±10%")
        self.assertEqual(capacitor_rows["dielectric"]["Original PDF value"], "X7R")
        self.assertNotEqual(capacitor_rows["capacitance"]["Original PDF value"], "6")
        self.assertNotEqual(capacitor_rows["tolerance"]["Original PDF value"], "0.1 µF")
        self.assertNotEqual(capacitor_rows["dielectric"]["Original PDF value"], "High")

        inductor_pdf = {
            "pages": [{
                "page": 1,
                "text": (
                    "LQH32CN100K23L\n"
                    "10 µH Inductance\n"
                    "Inductance Tolerance Performance Electrode\n"
                    "±10%\n"
                ),
            }],
        }
        inductor_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                inductor_pdf, {}, "Inductor", original_mpn="LQH32CN100K23L"
            )
        }

        self.assertEqual(inductor_rows["inductance"]["Original PDF value"], "10 µH")
        self.assertEqual(inductor_rows["tolerance"]["Original PDF value"], "±10%")

    def test_bare_passive_number_requires_units_on_the_label(self):
        unit_label_pdf = {"pages": [{"page": 1, "text": "Capacitance (µF): 0.1"}]}
        no_unit_label_pdf = {"pages": [{"page": 1, "text": "Capacitance: 0.1"}]}

        unit_labeled = {
            row["Key"]: row for row in build_pdf_field_evidence(
                unit_label_pdf, {}, "Capacitor"
            )
        }
        missing_unit = {
            row["Key"]: row for row in build_pdf_field_evidence(
                no_unit_label_pdf, {}, "Capacitor"
            )
        }

        self.assertEqual(unit_labeled["capacitance"]["Original PDF value"], "0.1")
        self.assertEqual(missing_unit["capacitance"]["Original PDF value"], "Not found")

    def test_passive_inline_tolerance_and_capacitor_class_are_extracted_as_separate_values(self):
        capacitor_a = {"pages": [{"page": 3, "document": "Murata", "text": (
            "Capacitance 0.10 µF ± 10%\n"
            "Temperature characteristics (complied standard) X7R(EIA)\n"
        )}]}
        capacitor_b = {"pages": [{"page": 4, "document": "Murata", "text": (
            "Capacitance 0.10 µF ± 20%\n"
            "Temperature characteristics (complied standard) X5R(EIA)\n"
        )}]}
        capacitor_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                capacitor_a, capacitor_b, "Capacitor"
            )
        }
        self.assertEqual(capacitor_rows["capacitance"]["Original PDF value"], "0.10 µF")
        self.assertEqual(capacitor_rows["tolerance"]["Original PDF value"], "±10%")
        self.assertEqual(capacitor_rows["tolerance"]["Candidate PDF value"], "±20%")
        self.assertEqual(capacitor_rows["dielectric"]["Original PDF value"], "X7R")
        self.assertEqual(capacitor_rows["temperature_coefficient"]["Candidate PDF value"], "X5R")

        resistor_pdf = {"pages": [{"page": 1, "text": "Resistance 10 kΩ ±1%"}]}
        resistor_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                resistor_pdf, {}, "Resistor"
            )
        }
        self.assertEqual(resistor_rows["resistance"]["Original PDF value"], "10 kΩ")
        self.assertEqual(resistor_rows["tolerance"]["Original PDF value"], "±1%")

        inductor_pdf = {"pages": [{"page": 1, "text": "Inductance 10 µH ±10%"}]}
        inductor_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                inductor_pdf, {}, "Inductor"
            )
        }
        self.assertEqual(inductor_rows["inductance"]["Original PDF value"], "10 µH")
        self.assertEqual(inductor_rows["tolerance"]["Original PDF value"], "±10%")

    def test_capacitor_pdf_table_conditions_and_footnote_numbers_are_not_values(self):
        pdf = {"pages": [{"page": 1, "document": "Murata", "text": (
            "(3) Temperature Characteristics (Public STD Code)\n"
            "X7R(EIA)\n"
            "Nominal Capacitance (pF): 0.125 max (C >= 3.3 µF)\n"
        )}]}
        rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                pdf, {}, "Capacitor"
            )
        }
        self.assertEqual(rows["dielectric"]["Original PDF value"], "X7R")
        self.assertEqual(rows["temperature_coefficient"]["Original PDF value"], "X7R")
        self.assertEqual(rows["capacitance"]["Original PDF value"], "Not found")
        self.assertNotEqual(rows["temperature_coefficient"]["Original PDF value"], "3")

        unit_column_pdf = {"pages": [{"page": 1, "text": (
            "Capacitance (µF): 0.10 ±10%\n"
        )}]}
        unit_column_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                unit_column_pdf, {}, "Capacitor"
            )
        }
        self.assertEqual(unit_column_rows["capacitance"]["Original PDF value"], "0.10")
        self.assertEqual(unit_column_rows["tolerance"]["Original PDF value"], "±10%")

    def test_murata_rated_value_table_recovers_split_columns_for_exact_orderable_part(self):
        pdf = {"pages": [{"page": 1, "document": "Murata Reference Sheet", "text": (
            "GRM188R71C104KA01_ (0603, X7R:EIA, 0.1uF, DC16V)\n"
            "_: packaging code\n"
            "4.Rated value\n"
            "5.Package\n"
            "(4)\n"
            "Rated\n"
            "Voltage\n"
            "Packaging Unit\n"
            "DC 16 V\n"
            "(6)\n"
            "Capacitance\n"
            "Tolerance\n"
            "0.1 uF\n"
            "Specifications and Test\n"
            "Methods\n"
            "(Operating\n"
            "Temp. Range)\n"
            "±10 %\n"
            "(3) Temperature Characteristics\n"
            "(Public STD Code):X7R(EIA)\n"
            "(5) Nominal\n"
            "Capacitance\n"
            "D\n"
            "f180mm Reel\n"
            "J\n"
            "f330mm Reel\n"
            "7.Q or Dissipation Factor\n"
            "0.125 max (C >= 3.3 µF)\n"
        )}]}

        rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                pdf, {}, "Capacitor", original_mpn="GRM188R71C104KA01D"
            )
        }

        self.assertEqual(rows["capacitance"]["Original PDF value"], "0.1 uF")
        self.assertEqual(rows["tolerance"]["Original PDF value"], "±10 %")
        self.assertEqual(rows["rated_voltage"]["Original PDF value"], "DC 16 V")
        self.assertEqual(rows["dielectric"]["Original PDF value"], "X7R")
        self.assertEqual(rows["capacitance"]["Original PDF page"], "Murata Reference Sheet p. 1")
        self.assertNotIn("0.125", rows["capacitance"]["Original PDF value"])

    def test_bjt_polarity_and_hfe_do_not_capture_neighboring_text(self):
        pdf = {
            "available": True,
            "pages": [{
                "page": 1,
                "document": "Example transistor datasheet",
                "text": (
                    "NPN General Purpose Amplifier\n"
                    "DC current gain – Kollektor-Basis-Stromverhältnis 1)\n"
                    "Collector-Base-voltage – Kollektor-Basis-Spannung E open VCBO 60 V\n"
                    "Collector current – Kollektorstrom DC IC 200 mA\n"
                    "Power dissipation – Verlustleistung Ptot 625 mW\n"
                    "DC current gain (hFE): 100 @ Ic=10mA, Vce=1V\n"
                    "Gain bandwidth product fT: 300 MHz"
                ),
            }],
        }

        rows = build_pdf_field_evidence(pdf, {}, "Bipolar transistor")
        values = {row["Key"]: row for row in rows}

        self.assertEqual(values["device_type"]["Original PDF value"], "NPN")
        self.assertIn("100", values["dc_current_gain"]["Original PDF value"])
        self.assertNotIn("300", values["dc_current_gain"]["Original PDF value"])
        self.assertEqual(values["collector_base_voltage"]["Original PDF value"], "Not found")
        self.assertEqual(values["collector_current"]["Original PDF value"], "Not found")
        self.assertEqual(values["power_dissipation"]["Original PDF value"], "Not found")
        self.assertEqual(values["transition_frequency"]["Original PDF value"], "300 MHz")

    def test_hfe_table_does_not_transfer_a_sibling_part_measurement(self):
        pdf = {
            "available": True,
            "pages": [
                {"page": 1, "text": "Diotec Semiconductor 2N3904"},
                {
                    "page": 2,
                    "document": "Diotec transistor datasheet",
                    "text": (
                        "DC current gain (hFE)\n"
                        "2N3906\n"
                        "IC = 0.1 mA, VCE = 1 V\n"
                        "IC = 1 mA, VCE = 1 V\n"
                        "hFE\n40\n70"
                    ),
                },
            ],
        }
        hfe = next(
            row for row in build_pdf_field_evidence(
                pdf,
                {},
                "Bipolar transistor",
                original_mpn="2N3904",
            )
            if row["Key"] == "dc_current_gain"
        )
        self.assertEqual(hfe["Original PDF value"], "Not found")
        self.assertEqual(hfe["Original PDF measurements"], [])

    def test_hfe_values_with_missing_or_different_conditions_need_verification(self):
        profile = datasheet_comparison.get_family_profile("Bipolar transistor")
        hfe_spec = next(
            spec for spec in datasheet_comparison.comparison_fields(profile)
            if spec.key == "dc_current_gain"
        )

        status, note = datasheet_comparison.compare_field_values(
            "40 @ Ic=0.1mA, VCE=1V",
            "100 @ 10mA, 1V",
            hfe_spec,
        )
        self.assertEqual(status, "Needs data")
        self.assertIn("matching stated test conditions", note)

        status, note = datasheet_comparison.compare_field_values(
            "40",
            "100 @ 10mA, 1V",
            hfe_spec,
        )
        self.assertEqual(status, "Needs data")
        self.assertIn("Part A: Not stated", note)

    def test_hfe_difference_is_only_conflicting_under_matching_conditions(self):
        profile = datasheet_comparison.get_family_profile("Bipolar transistor")
        hfe_spec = next(
            spec for spec in datasheet_comparison.comparison_fields(profile)
            if spec.key == "dc_current_gain"
        )

        status, _note = datasheet_comparison.compare_field_values(
            "40 @ Ic=10mA, VCE=1V",
            "100 @ 10mA, 1V",
            hfe_spec,
        )
        self.assertEqual(status, "Different")

    def test_hfe_equal_values_with_equivalent_condition_formats_match(self):
        profile = datasheet_comparison.get_family_profile("Bipolar transistor")
        hfe_spec = next(
            spec for spec in datasheet_comparison.comparison_fields(profile)
            if spec.key == "dc_current_gain"
        )

        status, _note = datasheet_comparison.compare_field_values(
            "100 @ Ic=10 mA, VCE=1 V",
            "100 @ 10mA, 1V",
            hfe_spec,
        )
        self.assertEqual(status, "Match")

    def test_hfe_datasheet_without_extracted_condition_is_not_a_source_conflict(self):
        row = {
            "Attribute": "hFE",
            "Key": "dc_current_gain",
            "Original": "100 @ 10mA, 1V",
            "Candidate": "",
            "Status": "Needs data",
        }
        pdf = {
            "available": True,
            "pages": [
                {"page": 1, "text": "Diotec Semiconductor 2N3904"},
                {"page": 2, "text": "DC current gain (hFE): 40"},
            ],
        }

        merged, identity, _warnings = datasheet_comparison.merge_verified_datasheet_rows(
            [row],
            family="Bipolar transistor",
            document_a=pdf,
            document_b=None,
            manufacturer_a="Diotec Semiconductor",
            mpn_a="2N3904",
        )

        self.assertTrue(identity["part_a"]["verified"])
        self.assertEqual(merged[0]["Status"], "Needs data")
        self.assertIn("test conditions", merged[0]["Evidence"].casefold())
        self.assertNotIn("conflict", merged[0]["Evidence"].casefold())

    def test_hfe_table_selects_measurement_matching_supplier_conditions(self):
        row = {
            "Attribute": "hFE",
            "Key": "dc_current_gain",
            "Original": "100 @ 10mA, 1V",
            "Candidate": "",
            "Status": "Needs data",
        }
        pdf = {
            "available": True,
            "pages": [
                {"page": 1, "text": "Diotec Semiconductor 2N3904"},
                {
                    "page": 2,
                    "document": "Diotec 2N3904 datasheet",
                    "text": (
                        "DC current gain – Kollektor-Basis-Stromverhältnis 1)\n"
                        "IC = 0.1 mA, VCE = 1 V\n"
                        "IC = 1 mA, VCE = 1 V\n"
                        "IC = 10 mA, VCE = 1 V\n"
                        "IC = 50 mA, VCE = 1 V\n"
                        "IC = 100 mA, VCE = 1 V\n"
                        "hFE\n40\n70\n100\n60\n30\n–\n–\n–\n–\n–"
                    ),
                },
            ],
        }

        pdf_row = next(
            item for item in build_pdf_field_evidence(pdf, {}, "Bipolar transistor")
            if item["Key"] == "dc_current_gain"
        )
        self.assertEqual(len(pdf_row["Original PDF measurements"]), 5)

        merged, identity, _warnings = datasheet_comparison.merge_verified_datasheet_rows(
            [row],
            family="Bipolar transistor",
            document_a=pdf,
            document_b=None,
            manufacturer_a="Diotec Semiconductor",
            mpn_a="2N3904",
        )

        self.assertTrue(identity["part_a"]["verified"])
        self.assertEqual(merged[0]["Status"], "Needs data")
        self.assertIn("100 @ Ic=10 mA, VCE=1 V", merged[0]["Original"])
        self.assertIn("100 @ Ic=10 mA, VCE=1 V", merged[0]["Evidence"])
        self.assertEqual(merged[0]["Part A test condition"], "Ic=10 mA, VCE=1 V")
        self.assertIn("matching hFE test conditions", merged[0]["Evidence"])
        self.assertNotIn("conflict", merged[0]["Evidence"].casefold())

    def test_pdf_headers_without_values_are_not_mistaken_for_matches(self):
        pdf = {"available": True, "pages": [{"page": 3, "text": "Package\nPin count\nSupply voltage (V)"}]}
        rows = build_pdf_field_evidence(pdf, pdf, "Integrated Circuit")
        values = {row["Key"]: row for row in rows}
        self.assertEqual(values["package"]["Status"], "Needs data")
        self.assertEqual(values["pin_count"]["Status"], "Needs data")
        self.assertEqual(values["voltage_range"]["Status"], "Needs data")

    def test_generic_powerpad_phrase_is_not_a_package_conflict_or_match(self):
        pdf = {
            "available": True,
            "final_url": "https://manufacturer.example/datasheet.pdf",
            "evidence_sources": [{
                "url": "https://manufacturer.example/datasheet.pdf",
                "retrieved_at": "2026-11-20T12:00:00Z",
            }],
            "pages": [{
                "page": 1,
                "document": "TI datasheet Rev L",
                "text": "PowerPAD integrated circuit package",
            }],
        }

        row = next(
            row for row in build_pdf_field_evidence(pdf, pdf, "Regulator")
            if row["Key"] == "package"
        )

        self.assertEqual(row["Status"], "Needs data")
        self.assertEqual(row["Original PDF value"], "Not found")
        self.assertEqual(row["Original PDF evidence"], "Not found")
        self.assertIn("package-outline drawing", row["Evidence"])

    def test_prose_about_package_ranges_and_pin_count_is_not_a_field_value(self):
        pdf = {
            "available": True,
            "pages": [
                {
                    "page": 9,
                    "text": "Package types: from 36 pins to 100 pins. Depending on the device chosen, different sets of implementation.",
                },
                {
                    "page": 14,
                    "text": "Pin count implementation, with a reduced pin count and low-power consumption, while delivering.",
                },
            ],
        }
        rows = build_pdf_field_evidence(pdf, {}, "MCU / processor")
        values = {row["Key"]: row for row in rows}
        self.assertEqual(values["package"]["Original PDF value"], "Not found")
        self.assertEqual(values["pin_count"]["Original PDF value"], "Not found")
        self.assertEqual(values["package"]["Status"], "Needs data")
        self.assertEqual(values["pin_count"]["Status"], "Needs data")

    def test_package_extraction_rejects_narrative_after_split_package_label(self):
        pdf = {
            "available": True,
            "pages": [{
                "page": 10,
                "document": "Microchip EEPROM datasheet",
                "text": (
                    "24LC256-I/SN\n"
                    "Package\n"
                    "For the MSOP-8 package, up to two 24XX256 devices can be added "
                    "for up to 512-Kbit of address space."
                ),
            }],
        }

        row = next(
            row for row in build_pdf_field_evidence(
                pdf, {}, "Regulator", original_mpn="24LC256-I/SN"
            )
            if row["Key"] == "package"
        )

        self.assertEqual(row["Original PDF value"], "Not found")
        self.assertEqual(row["Status"], "Needs data")

    def test_explicit_hsoic_package_designation_is_preserved(self):
        pdf = {
            "available": True,
            "pages": [{
                "page": 3,
                "document": "TI datasheet Rev L",
                "text": "DDA Package 8-Pin HSOIC With Thermal Pad (Top View)",
            }],
        }

        row = next(
            row for row in build_pdf_field_evidence(pdf, pdf, "Regulator")
            if row["Key"] == "package"
        )

        self.assertEqual(row["Status"], "Match")
        self.assertIn("8-Pin HSOIC", row["Original PDF value"])
        self.assertIn("p. 3", row["Original PDF page"])

    def test_specific_package_page_is_preferred_over_generic_powerpad_phrase(self):
        pdf = {
            "available": True,
            "pages": [
                {"page": 1, "text": "PowerPAD integrated circuit package"},
                {"page": 3, "text": "Figure 4-1. DDA Package 8-Pin HSOIC With Thermal Pad (Top View)"},
            ],
        }

        row = next(
            row for row in build_pdf_field_evidence(pdf, pdf, "Regulator")
            if row["Key"] == "package"
        )

        self.assertIn("8-Pin HSOIC", row["Original PDF value"])
        self.assertIn("p. 3", row["Original PDF page"])
        self.assertEqual(row["Status"], "Match")

    def test_pdf_package_evidence_is_not_taken_from_an_ambiguous_family_datasheet(self):
        pdf = {
            "available": True,
            "pages": [
                {
                    "page": 2,
                    "text": "LM317DCYR Adjustable Regulator\nDCY Package 4-Pin SOT-223",
                },
                {
                    "page": 7,
                    "text": "LM317DCYR and LM317MDCYR ordering options\nDDA Package 8-Pin SOIC",
                },
            ],
        }

        row = next(
            row for row in build_pdf_field_evidence(
                pdf,
                pdf,
                "Regulator",
                original_mpn="LM317DCYR",
                candidate_mpn="LM317DCYR",
            )
            if row["Key"] == "package"
        )

        self.assertEqual(row["Original PDF value"], "Not found")
        self.assertEqual(row["Candidate PDF value"], "Not found")
        self.assertEqual(row["Status"], "Needs data")
        self.assertIn("No unique package designation", row["Evidence"])

    def test_pdf_package_requires_exact_mpn_identity_when_available(self):
        pdf = {
            "available": True,
            "pages": [{
                "page": 2,
                "text": "LM317 family\nPackage: 4-Pin SOT-223",
            }],
        }

        row = next(
            row for row in build_pdf_field_evidence(
                pdf,
                pdf,
                "Regulator",
                original_mpn="LM317DCYR",
                candidate_mpn="LM317DCYR",
            )
            if row["Key"] == "package"
        )

        self.assertEqual(row["Original PDF value"], "Not found")
        self.assertEqual(row["Status"], "Needs data")

    def test_pdf_mpn_identity_does_not_accept_a_longer_order_code_prefix(self):
        pdf = {
            "available": True,
            "pages": [{
                "page": 2,
                "text": "LM317DCYR adjustable regulator, SOT-223 package",
            }],
        }

        row = next(
            row for row in build_pdf_field_evidence(
                pdf,
                pdf,
                "Regulator",
                original_mpn="LM317D",
                candidate_mpn="LM317D",
            )
            if row["Key"] == "package"
        )

        self.assertEqual(row["Original PDF value"], "Not found")
        self.assertEqual(row["Candidate PDF value"], "Not found")
        self.assertEqual(row["Status"], "Needs data")

    def test_pdf_mpn_identity_accepts_exact_code_with_surrounding_text(self):
        pdf = {
            "available": True,
            "pages": [{
                "page": 2,
                "text": "LM317DCYR adjustable regulator\nPackage: 4-Pin SOT-223",
            }],
        }

        row = next(
            row for row in build_pdf_field_evidence(
                pdf,
                pdf,
                "Regulator",
                original_mpn="LM317DCYR",
                candidate_mpn="LM317DCYR",
            )
            if row["Key"] == "package"
        )

        self.assertEqual(row["Original PDF value"], "4-Pin SOT-223")
        self.assertEqual(row["Status"], "Match")

    def test_dimension_excerpts_keep_document_and_page_citations(self):
        pdf = {
            "available": True,
            "final_url": "https://manufacturer.example/datasheet.pdf",
            "evidence_sources": [{
                "url": "https://manufacturer.example/datasheet.pdf",
                "retrieved_at": "2026-11-20T12:00:00Z",
            }],
            "pages": [{
                "page": 12,
                "document": "MCU datasheet Rev D",
                "text": "Package outline dimensions\nBody length 10.0 mm\nBody width 10.0 mm\nLead pitch 0.8 mm",
            }],
        }
        excerpts = extract_datasheet_dimension_evidence(pdf)
        self.assertTrue(excerpts)
        self.assertEqual(excerpts[0]["document"], "MCU datasheet Rev D")
        self.assertEqual(excerpts[0]["page"], 12)
        self.assertIn("10.0 mm", excerpts[0]["excerpt"])
        self.assertEqual(excerpts[0]["source_url"], "https://manufacturer.example/datasheet.pdf")
        self.assertEqual(excerpts[0]["retrieved_at"], "2026-11-20T12:00:00Z")

    def test_dimension_evidence_only_shows_expected_package_drawings(self):
        pdf = {
            "pages": [
                {
                    "page": 22,
                    "text": (
                        "20X — 20-lead TSSOP\\n"
                        "Package outline dimensions\\n"
                        "Body width 4.4 mm\\nLead pitch 0.65 mm"
                    ),
                },
                {
                    "page": 24,
                    "text": (
                        "20J — 20-lead Plastic J-leaded Chip Carrier (PLCC)\\n"
                        "Package outline dimensions\\n"
                        "Body width 10.033 mm\\nLead pitch 1.270 mm"
                    ),
                },
            ]
        }

        excerpts = extract_datasheet_dimension_evidence(
            pdf, expected_package="20-LCC (J-Lead)"
        )

        self.assertTrue(excerpts)
        self.assertTrue(all(item["page"] == 24 for item in excerpts))
        self.assertTrue(all("10.033 mm" in item["excerpt"] for item in excerpts))
        self.assertTrue(all("4.4 mm" not in item["excerpt"] for item in excerpts))

    def test_dimension_evidence_drops_wrong_package_excerpt_from_mixed_family_page(self):
        pdf = {
            "pages": [
                {
                    "page": 20,
                    "text": (
                        "Ordering code ATF16V8B-15JU package 20J\n"
                        "Package type 20X 20-lead, 4.4mm wide, "
                        "Plastic Thin Shrink Small Outline (TSSOP)\n"
                    ),
                },
                {
                    "page": 23,
                    "text": (
                        "20J — 20-lead Plastic J-leaded Chip Carrier (PLCC)\n"
                        "COMMON DIMENSIONS\n"
                        "(Unit of Measure = mm)\n"
                        "SYMBOL MIN NOM MAX NOTE\n"
                        "A 4.191 – 4.572\n"
                        "A1 2.286 – 3.048\n"
                        "D 9.779 – 10.033\n"
                        "D1 8.890 – 9.042 Note 2\n"
                        "e 1.270 TYP\n"
                        "Notes:\n"
                        "Lead coplanarity is 0.102 mm maximum"
                    ),
                },
            ]
        }

        excerpts = extract_datasheet_dimension_evidence(
            pdf, expected_package="20-LCC (J-Lead)"
        )

        self.assertTrue(excerpts)
        self.assertTrue(all(item["page"] == 23 for item in excerpts))
        self.assertTrue(all("TSSOP" not in item["excerpt"] for item in excerpts))
        self.assertTrue(any("D 9.779 – 10.033 mm" in item["excerpt"] for item in excerpts))
        self.assertTrue(any("D1 8.890 – 9.042 mm" in item["excerpt"] for item in excerpts))

    def test_atf16v8b_20j_table_matches_native_pdf_text_order(self):
        # pypdf extracts the package-dimension rows before the COMMON DIMENSIONS
        # heading in the manufacturer's ATF16V8B datasheet. It also preserves
        # case-sensitive symbols E (body width) and e (lead pitch).
        pdf = {
            "pages": [{
                "page": 24,
                "text": (
                    "13.2 20X — 20-lead TSSOP\n"
                    "D 6.40 6.50 6.60\n"
                    "E1 4.30 4.40 4.50\n"
                    "COMMON DIMENSIONS (Unit of Measure = mm)\n"
                    "13.4 20J — 20-lead PLCC\n"
                    "Notes: 1. This package conforms to JEDEC MS-018\n"
                    "3. Lead coplanarity is 0.004\" (0.102mm) maximum\n"
                    "A 4.191 – 4.572\n"
                    "A1 2.286 – 3.048\n"
                    "A2 0.508 – –\n"
                    "D 9.779 – 10.033\n"
                    "D1 8.890 – 9.042 Note 2\n"
                    "E 9.779 – 10.033\n"
                    "E1 8.890 – 9.042 Note 2\n"
                    "D2/E2 7.366 – 8.382\n"
                    "B 0.660 – 0.813\n"
                    "B1 0.330 – 0.533\n"
                    "e 1.270 TYP\n"
                    "COMMON DIMENSIONS\n"
                    "(Unit of Measure = mm)\n"
                    "SYMBOL MIN NOM MAX NOTE\n"
                ),
            }]
        }

        excerpts = extract_datasheet_dimension_evidence(
            pdf, expected_package="20-LCC (J-Lead)"
        )

        table_excerpt = next(
            item["excerpt"] for item in excerpts
            if "Package outline table" in item["excerpt"]
        )
        self.assertIn("D 9.779 – 10.033 mm", table_excerpt)
        self.assertIn("E 9.779 – 10.033 mm", table_excerpt)
        self.assertIn("e 1.270 TYP mm", table_excerpt)
        self.assertNotIn("6.40", table_excerpt)
        self.assertNotIn("TSSOP", table_excerpt)

    def test_dimension_evidence_deduplicates_repeated_geometry_lines(self):
        excerpts = extract_datasheet_dimension_evidence(
            {
                "pages": [{
                    "page": 12,
                    "text": "Package outline dimensions\nBody length 10.0 mm\nBody length 10.0 mm",
                }]
            }
        )
        self.assertEqual(len(excerpts), 1)

    def test_dimension_excerpts_exclude_prose_without_measured_geometry(self):
        excerpts = extract_datasheet_dimension_evidence(
            {
                "pages": [{
                    "page": 9,
                    "text": "Package types: from 36 pins to 100 pins. Depending on the device chosen, different implementations.",
                }]
            }
        )
        self.assertEqual(excerpts, [])

    def test_product_page_datasheet_link_is_followed_and_pdf_is_extracted(self):
        import fitz

        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), "Package: LQFP-48")
        pdf_payload = document.tobytes()
        document.close()

        class Response:
            def __init__(self, payload, content_type):
                self.payload = payload
                self.status_code = 200
                self.headers = {"Content-Type": content_type}

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size):
                yield self.payload

            def close(self):
                return None

        responses = [
            Response(
                b'<html><a href="/docs/stm32.pdf">Official datasheet PDF</a></html>',
                "text/html",
            ),
            Response(pdf_payload, "application/pdf"),
        ]
        with (
            mock.patch.object(datasheet_comparison, "_public_datasheet_url", return_value=True),
            mock.patch.object(
                datasheet_comparison.requests,
                "get",
                side_effect=responses,
                create=True,
            ),
        ):
            result = extract_datasheet_text("https://parts.example.com/stm32f103c8t6")

        self.assertTrue(result["available"])
        self.assertEqual(result["retrieval_path"], "product_page_pdf_link")
        self.assertEqual(result["pages"][0]["text"], "Package: LQFP-48")
        self.assertEqual(
            result["final_url"],
            "https://parts.example.com/docs/stm32.pdf",
        )

    def test_pdf_with_octet_stream_content_type_uses_pdf_size_limit(self):
        import fitz

        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), "Package: LQFP-48")
        payload = document.tobytes() + (b"\n" * (2 * 1024 * 1024))
        document.close()

        class Response:
            status_code = 200
            headers = {"Content-Type": "application/octet-stream"}

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size):
                yield payload

            def close(self):
                return None

        with (
            mock.patch.object(datasheet_comparison, "_public_datasheet_url", return_value=True),
            mock.patch.object(datasheet_comparison.requests, "get", return_value=Response(), create=True),
        ):
            result = extract_datasheet_text("https://parts.example.com/unknown-type")
        self.assertTrue(result["available"])
        self.assertIn("Package: LQFP-48", result["pages"][0]["text"])

    def test_matching_dimension_labels_with_different_values_flag_a_conflict(self):
        findings = compare_datasheet_dimension_evidence(
            [{"excerpt": "Package outline · Body length 10.0 mm · Lead pitch 0.8 mm"}],
            [{"excerpt": "Package outline · Body length 12.0 mm · Lead pitch 0.8 mm"}],
        )
        self.assertEqual(len(findings), 1)
        self.assertIn("body length", findings[0])
        self.assertIn("10 mm vs 12 mm", findings[0])

    def test_dimension_comparison_normalizes_decimal_comma(self):
        comma_pdf_excerpts = extract_datasheet_dimension_evidence({
            "pages": [{
                "page": 6,
                "text": "Package outline dimensions\nBall pitch 0,8 mm",
            }],
        })
        dot_pdf_excerpts = extract_datasheet_dimension_evidence({
            "pages": [{
                "page": 6,
                "text": "Package outline dimensions\nBall pitch 0.8 mm",
            }],
        })
        matching = compare_datasheet_dimension_evidence(
            comma_pdf_excerpts,
            dot_pdf_excerpts,
        )
        different = compare_datasheet_dimension_evidence(
            [{"excerpt": "Package outline · Ball pitch 0,8 mm"}],
            [{"excerpt": "Package outline · Ball pitch 0.6 mm"}],
        )
        self.assertEqual(matching, [])
        self.assertIn("0,8 mm", comma_pdf_excerpts[0]["excerpt"])
        self.assertEqual(len(different), 1)
        self.assertIn("0.8 mm vs 0.6 mm", different[0])

    def test_asic_live_shaped_pdf_values_keep_temperature_sign_and_reject_unrelated_text(self):
        pdf = {"pages": [{
            "page": 97,
            "document": "Siemens ERTEC datasheet",
            "text": (
                "Operating Temperature -40°C to +85°C\n"
                "Power Supply Voltage 3.3V\n"
                "All Resistors are +-1% 1/16W\n"
                "Basic Configuration 67\n"
                "Configuration step: 64 KByte\n"
            ),
        }]}
        rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(pdf, {}, "ASIC / custom IC")
        }
        self.assertEqual(
            rows["temperature_range"]["Original PDF value"],
            "-40°C to +85°C",
        )
        self.assertEqual(rows["voltage_range"]["Original PDF value"], "3.3V")
        self.assertEqual(rows["pinout"]["Original PDF value"], "Not found")
        self.assertEqual(rows["architecture"]["Original PDF value"], "Not found")

    def test_asic_supply_voltage_does_not_accept_a_neighboring_power_rating(self):
        pdf = {"pages": [{
            "page": 97,
            "text": "Supply Voltage\nAll Resistors are +-1% 1/16W",
        }]}
        rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(pdf, {}, "ASIC / custom IC")
        }
        self.assertEqual(rows["voltage_range"]["Original PDF value"], "Not found")

    def test_asic_function_requires_an_explicit_function_label(self):
        broad_prose = {"pages": [{
            "page": 1,
            "text": "Application details: the function includes PROFINET communications.",
        }]}
        explicit_function = {"pages": [{
            "page": 1,
            "text": "ASIC function: PROFINET IO ERTEC 200P-2",
        }]}
        broad_rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(broad_prose, {}, "ASIC / custom IC")
        }
        explicit_rows = {
            row["Key"]: row
            for row in build_pdf_field_evidence(explicit_function, {}, "ASIC / custom IC")
        }
        self.assertEqual(broad_rows["architecture"]["Original PDF value"], "Not found")
        self.assertEqual(
            explicit_rows["architecture"]["Original PDF value"],
            "PROFINET IO ERTEC 200P-2",
        )

    def test_review_evidence_marks_unavailable_pdfs_as_unavailable(self):
        result = build_datasheet_review_evidence(
            {"available": False, "reason": "No text", "pages": []},
            {"available": False, "reason": "No text", "pages": []},
            "Integrated Circuit",
        )
        self.assertFalse(result["source"]["available"])
        self.assertFalse(result["candidate"]["available"])
        self.assertTrue(all(row["Status"] == "Needs data" for row in result["field_evidence"]))

    def test_datasheet_fetcher_rejects_local_and_insecure_urls(self):
        for url in (
            "http://8.8.8.8/example.pdf",
            "https://127.0.0.1/example.pdf",
            "https://localhost/example.pdf",
            "https://supplier.example:badport/datasheet.pdf",
            "file:///etc/passwd",
        ):
            with self.subTest(url=url):
                result = extract_datasheet_text(url)
                self.assertFalse(result["available"])
                self.assertEqual(result["pages"], [])

    def test_pdf_evidence_is_a_professional_entitlement(self):
        self.assertFalse(get_plan("Starter")["datasheet_comparison"])
        self.assertTrue(get_plan("Professional")["datasheet_comparison"])
        self.assertTrue(get_plan("Business")["datasheet_comparison"])

    def test_close_match_scores_above_candidate_with_documented_differences(self):
        close = build_recommendation_score_breakdown(
            69, 95, {"Match": 8, "Different": 0, "Needs data": 1},
            is_explicit_substitute=False,
        )
        different = build_recommendation_score_breakdown(
            69, 70, {"Match": 4, "Different": 3, "Needs data": 2},
            is_explicit_substitute=False,
        )
        self.assertGreater(close["recommendation_score"], different["recommendation_score"])
        self.assertEqual(close["matches"], 8)
        self.assertEqual(different["differences"], 3)


    def test_supplier_listed_direct_substitute_is_not_inflated_when_evidence_is_sparse(self):
        score = build_recommendation_score_breakdown(
            60, 55, {"Match": 2, "Different": 0, "Needs data": 7},
            is_explicit_substitute=True,
        )
        # Direct relationship must remain separate from engineering confidence;
        # sparse packaging-only matches must not floor recommendation to 85+.
        self.assertLess(score["recommendation_score"], 85)

    def test_supplier_listed_direct_with_substantial_engineering_coverage_keeps_floor(self):
        score = build_recommendation_score_breakdown(
            60, 80, {"Match": 6, "Different": 0, "Needs data": 1},
            is_explicit_substitute=True,
        )
        self.assertGreaterEqual(score["recommendation_score"], 85)


    def test_capacitor_uses_rated_voltage_not_ic_supply_voltage(self):
        result = build_datasheet_comparison(
            {"description": "Ceramic capacitor", "package": "0603", "rated_voltage": "50V"},
            {"description": "Ceramic capacitor", "package": "0603", "rated_voltage": "50V"},
        )
        fields = {row["Attribute"]: row for row in result["rows"]}
        self.assertEqual(fields["Rated voltage"]["Status"], "Listing agreement")
        self.assertNotIn("Supply voltage", fields)

    def test_surface_mount_mlcc_and_smd_mounting_values_match(self):
        result = build_datasheet_comparison(
            {
                "description": "Ceramic capacitor",
                "mounting_style": "Surface Mount, MLCC",
            },
            {
                "description": "Ceramic capacitor",
                "mounting_style": "SMD",
            },
        )
        statuses = {row["Attribute"]: row["Status"] for row in result["rows"]}
        self.assertEqual(statuses["Mounting"], "Listing agreement")
        self.assertEqual(normalize_mounting_style("Surface Mount, MLCC"), "smd")
        self.assertEqual(normalize_mounting_style("SMT"), "smd")

    def test_through_hole_versus_smd_mounting_remains_different(self):
        result = build_datasheet_comparison(
            {"description": "Ceramic capacitor", "mounting_style": "Through Hole"},
            {"description": "Ceramic capacitor", "mounting_style": "SMD"},
        )
        statuses = {row["Attribute"]: row["Status"] for row in result["rows"]}
        self.assertEqual(statuses["Mounting"], "Different")

    def test_passive_families_do_not_include_pin_count_rows(self):
        cases = (
            {"description": "Ceramic capacitor 0.1uF", "package": "0603", "pin_count": 603},
            {"description": "Thick film resistor 10k", "package": "0603", "pin_count": 603},
            {"description": "Power inductor 10uH", "package": "6x6mm", "pin_count": 603},
        )
        for original in cases:
            with self.subTest(description=original["description"]):
                rows = build_datasheet_comparison(original, dict(original))["rows"]
                attributes = {row["Attribute"] for row in rows}
                self.assertNotIn("Pin count", attributes)
                self.assertIn("Package", attributes)

    def test_engineering_evidence_assessment_high_coverage(self):
        from src.datasheet_comparison import build_engineering_evidence_assessment

        assessment = build_engineering_evidence_assessment(
            {"Match": 7, "Different": 0, "Needs data": 1},
            classification="Verified direct substitute",
            substitute_type="Direct",
            evidence_source="DigiKey",
            supplier_relationship_evidence=[{
                "supplier": "DigiKey",
                "substitute_type": "Direct",
                "summary": "DigiKey relationship: Direct.",
                "source_url": "https://www.digikey.com/example",
                "original_mpn": "C0603C104K5RACTU",
                "candidate_mpn": "C0603C104K5RAC3121",
            }],
        )
        self.assertGreaterEqual(assessment["engineering_comparison_confidence"], 82)
        self.assertEqual(assessment["supplier_relationship_confidence"], 95)
        self.assertIn("DigiKey relationship: Direct.", assessment["supplier_relationship_summary"])
        self.assertNotIn(
            "DigiKey identifies this candidate as a Direct substitute for the original part number.",
            assessment["supplier_relationship_summary"],
        )
        self.assertIn("7 parametric matches", assessment["engineering_evidence_summary"])

    def test_engineering_evidence_assessment_sparse_coverage(self):
        from src.datasheet_comparison import build_engineering_evidence_assessment

        assessment = build_engineering_evidence_assessment(
            {"Match": 1, "Different": 0, "Needs data": 7},
            classification="Verified direct substitute",
            substitute_type="Direct",
            evidence_source="DigiKey",
            supplier_relationship_evidence=[{
                "supplier": "DigiKey",
                "substitute_type": "Direct",
                "summary": "DigiKey relationship: Direct.",
                "original_mpn": "C0603C104K5RACTU",
                "candidate_mpn": "C0603C104K5RAC3121",
            }],
        )
        self.assertLess(assessment["engineering_comparison_confidence"], 55)
        self.assertEqual(assessment["supplier_relationship_confidence"], 95)
        self.assertIn("incomplete", assessment["engineering_evidence_summary"])




    def test_inline_passive_tolerance_ignores_sibling_mpn_rows(self):
        profile = datasheet_comparison.get_family_profile("Resistor")
        pdf = {
            "pages": [{
                "page": 1,
                "text": (
                    "Yageo RC0603FR-0710KL\n"
                    "Resistance: RC0603FR-0710KM 10k Ohm ±1%"
                ),
            }],
        }
        value, _citation, _excerpt = datasheet_comparison._find_inline_passive_tolerance(
            pdf,
            profile,
            orderable_part_number="RC0603FR-0710KL",
        )
        self.assertEqual(value, "")

    def test_frequency_value_is_bound_to_the_exact_part_row(self):
        sibling_pdf = {
            "available": True,
            "pages": [{
                "page": 1,
                "document": "Microchip 24xx256 datasheet",
                "text": (
                    "Microchip 24LC256-I/SN\n"
                    "Maximum Clock Frequency: 24AA256 400 kHz"
                ),
            }],
        }
        sibling_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                sibling_pdf, {}, "Logic / interface IC",
                original_mpn="24LC256-I/SN",
            )
        }
        self.assertEqual(sibling_rows["frequency_mhz"]["Original PDF value"], "Not found")
        self.assertEqual(sibling_rows["frequency_mhz"]["Status"], "Needs data")

        exact_family_row_pdf = {
            "available": True,
            "pages": [{
                "page": 1,
                "document": "Microchip 24xx256 datasheet",
                "text": (
                    "Microchip 24LC256-I/SN\n"
                    "Maximum Clock Frequency: 24LC256 400 kHz"
                ),
            }],
        }
        exact_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                exact_family_row_pdf, {}, "Logic / interface IC",
                original_mpn="24LC256-I/SN",
            )
        }
        self.assertEqual(exact_rows["frequency_mhz"]["Original PDF value"], "400 kHz")

        wrapped_sibling_pdf = {
            "available": True,
            "pages": [{
                "page": 1,
                "document": "Microchip 24xx256 datasheet",
                "text": (
                    "Microchip 24LC256-I/SN\n"
                    "24AA256\n"
                    "Maximum Clock Frequency\n"
                    "400 kHz"
                ),
            }],
        }
        wrapped_sibling_rows = {
            row["Key"]: row for row in build_pdf_field_evidence(
                wrapped_sibling_pdf, {}, "Logic / interface IC",
                original_mpn="24LC256-I/SN",
            )
        }
        self.assertEqual(
            wrapped_sibling_rows["frequency_mhz"]["Original PDF value"],
            "Not found",
        )

    def test_unextracted_field_is_not_reported_as_absent_from_the_full_datasheet(self):
        row = {
            "Attribute": "Key performance limit",
            "Key": "frequency_mhz",
            "Original": "400 kHz",
            "Candidate": "",
            "Status": "Needs data",
        }
        pdf = {
            "available": True,
            "pages": [{
                "page": 1,
                "document": "Microchip 24LC256-I/SN datasheet",
                "text": "Microchip 24LC256-I/SN",
            }],
        }
        merged, identity, _warnings = datasheet_comparison.merge_verified_datasheet_rows(
            [row],
            family="Logic / interface IC",
            document_a=pdf,
            document_b=None,
            manufacturer_a="Microchip",
            mpn_a="24LC256-I/SN",
        )

        self.assertTrue(identity["part_a"]["verified"])
        self.assertIn("no value for this field was extracted", merged[0]["Evidence"].casefold())
        self.assertIn("does not establish that the full document omits it", merged[0]["Evidence"].casefold())
        self.assertNotIn("does not list this field", merged[0]["Evidence"].casefold())

    def test_extraction_summary_reports_page_caps_and_unreadable_pages(self):
        summary = datasheet_comparison.datasheet_extraction_summary({
            "available": True,
            "pages": [{"page": 1, "text": "readable"}, {"page": 2, "text": "readable"}],
            "text_page_count": 2,
            "document_page_count": 200,
            "pages_examined": 150,
            "page_cap_applied": True,
            "text_truncated": True,
            "image_only_page_count": 148,
            "search_complete": False,
            "extraction_method": "native_pdf_text",
            "ocr_supported": False,
        })
        self.assertIn("2 of 200 PDF page(s)", summary)
        self.assertIn("Only the first 150 pages were examined", summary)
        self.assertIn("not a full-document search", summary)
        self.assertIn("truncated", summary)
        self.assertIn("148 examined page(s) had no extractable text", summary)
        self.assertIn("OCR is not supported", summary)

    def test_extraction_summary_marks_unreported_limits_as_unknown(self):
        summary = datasheet_comparison.datasheet_extraction_summary({
            "available": True,
            "pages": [{"page": 1, "text": "readable"}],
        })
        self.assertIn("full-document coverage cannot be confirmed", summary)
        self.assertIn("text truncation", summary)
        self.assertIn("image-only pages", summary)


if __name__ == "__main__":
    unittest.main()
