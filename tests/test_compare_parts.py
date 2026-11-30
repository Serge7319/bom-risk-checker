"""Compare Parts regressions across shared family profiles."""
from __future__ import annotations

import unittest
from threading import Barrier
from pathlib import Path
from unittest.mock import patch

from src.datasheet_comparison import user_may_view_comparison_diagnostics
from src.parts_compare import (
    FINDING_COMPATIBLE,
    FINDING_MATERIAL,
    FINDING_NEEDS_DATA,
    FINDING_NEEDS_VERIFICATION,
    USER_FACING_COMPARE_COLUMNS,
    build_parts_comparison,
    _expected_package_for_dimension_evidence,
    claim_compare_parts_submit,
    derive_overall_finding,
    generate_parts_comparison_pdf,
    map_status_to_assessment,
    public_part_card,
    run_compare_parts,
    run_compare_parts_many,
    user_facing_compare_rows,
)


def _cap(a="0.1uF", v="50V", pkg="0603", **extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "C0603C104K5RACTU"),
        "manufacturer": "KEMET",
        "description": "Ceramic capacitor",
        "package": pkg,
        "mounting_style": "SMD",
        "capacitance": a,
        "rated_voltage": v,
        "dielectric": "X7R",
        "tolerance": "10%",
        "lifecycle_status": "Active",
        **extra,
    }


def _verified_cap_datasheet(*, mpn: str, manufacturer: str = "KEMET", capacitance="0.1 uF", voltage="50V") -> dict:
    """Identity-verified manufacturer PDF fixture that names manufacturer + exact MPN."""
    return {
        "available": True,
        "source_type": "manufacturer_pdf",
        "extraction_method": "native_pdf_text",
        "pages": [
            {
                "page": 1,
                "text": (
                    f"{manufacturer} {mpn}\n"
                    f"Ceramic Capacitor\n"
                    f"Capacitance: {capacitance}\n"
                    f"Rated Voltage: {voltage}\n"
                    f"Dielectric: X7R\n"
                    f"Tolerance: 10%\n"
                    f"Package: 0603\n"
                    f"Mounting Type: Surface Mount\n"
                ),
            }
        ],
    }


def _res(r="10k", p="0.1W", pkg="0603", **extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "RC0603FR-0710KL"),
        "manufacturer": "Yageo",
        "description": "Thick film resistor",
        "package": pkg,
        "mounting_style": "SMD",
        "resistance": r,
        "power_rating": p,
        "tolerance": "1%",
        "lifecycle_status": "Active",
        **extra,
    }


def _ind(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "LQH32CN100K23L"),
        "manufacturer": "Murata",
        "description": "Power inductor 10uH",
        "package": "1210",
        "mounting_style": "SMD",
        "inductance": "10uH",
        "rated_current": "450mA",
        "dcr": "0.3Ohm",
        **extra,
    }


def _diode(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "1N5819"),
        "manufacturer": "Onsemi",
        "description": "Schottky diode 40V",
        "package": "DO-41",
        "mounting_style": "Through Hole",
        "reverse_voltage": "40V",
        "forward_current": "1A",
        "forward_voltage": "0.6V",
        **extra,
    }


def _bjt(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "MMBT3904LT1G"),
        "manufacturer": "Onsemi",
        "description": "NPN transistor",
        "package": "SOT-23",
        "mounting_style": "SMD",
        "pin_count": 3,
        "polarity": "NPN",
        "collector_emitter_voltage": "40V",
        "collector_current": "200mA",
        "pinout": extra.pop("pinout", "1=B 2=E 3=C"),
        **extra,
    }


def _mosfet(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "2N7002"),
        "manufacturer": "Onsemi",
        "description": "N-Channel MOSFET 60V",
        "package": "SOT-23",
        "mounting_style": "SMD",
        "pin_count": 3,
        "drain_source_voltage": "60V",
        "continuous_drain_current": "115mA",
        "rds_on": "7.5Ohm",
        "pinout": extra.pop("pinout", "1=G 2=S 3=D"),
        **extra,
    }


def _mcu(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "STM32F103C8T6"),
        "manufacturer": "STMicroelectronics",
        "description": "ARM Cortex-M microcontroller",
        "package": "LQFP-48",
        "mounting_style": "SMD",
        "pin_count": 48,
        "supply_voltage_min": 2.0,
        "supply_voltage_max": 3.6,
        "memory_size": "64KB",
        **extra,
    }


def _fpga(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "XC7A35T-1CPG236C"),
        "manufacturer": "AMD",
        "description": "Artix-7 FPGA",
        "package": "CSBGA-236",
        "mounting_style": "SMD",
        "pin_count": 236,
        "logic_resources": "33280",
        **extra,
    }


def _connector(**extra):
    return {
        "manufacturer_part_number": extra.pop("mpn", "HDR-2x20"),
        "manufacturer": "Samtec",
        "description": "Board-to-board connector header",
        "package": "Through Hole",
        "mounting_style": "Through Hole",
        "positions": "40",
        "pitch": "2.54mm",
        "mating_style": "Header",
        **extra,
    }


class ComparePartsCoreTests(unittest.TestCase):
    def test_user_facing_columns_exclude_internal_metadata(self):
        comparison = build_parts_comparison(_cap(), _cap(mpn="C0603C104K5RACTU-ALT"))
        for row in comparison["rows"]:
            self.assertEqual(set(row), set(USER_FACING_COMPARE_COLUMNS))
            self.assertNotIn("CompareMode", row)
            self.assertNotIn("ValueRole", row)
            self.assertNotIn("Key", row)
            self.assertNotIn("Required", row)

    def test_capacitor_compatible_requires_verified_exact_mpn_datasheets(self):
        part_a = _cap()
        part_b = _cap(mpn="ALT-CAP")
        comparison = build_parts_comparison(
            part_a,
            part_b,
            datasheet_a=_verified_cap_datasheet(mpn=part_a["manufacturer_part_number"]),
            datasheet_b=_verified_cap_datasheet(mpn=part_b["manufacturer_part_number"]),
            extract_linked_datasheets=False,
        )
        self.assertEqual(comparison["family"], "Capacitor")
        self.assertEqual(comparison["finding"], FINDING_COMPATIBLE)
        self.assertTrue(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertTrue(comparison["datasheet_identity"]["part_b"]["verified"])
        self.assertFalse(comparison["supplier_substitute_claim"])

    def test_capacitor_unverified_datasheet_url_is_not_compatible(self):
        comparison = build_parts_comparison(
            _cap(datasheet_url="https://example.com/cap-a.pdf"),
            _cap(mpn="ALT-CAP", datasheet_url="https://example.com/cap-b.pdf"),
        )
        self.assertEqual(comparison["family"], "Capacitor")
        self.assertNotEqual(comparison["finding"], FINDING_COMPATIBLE)
        assessments = {row["Assessment"] for row in comparison["rows"]}
        self.assertNotIn(FINDING_COMPATIBLE, assessments)

    def test_capacitor_wrong_mpn_datasheet_stays_unverified(self):
        part_a = _cap()
        part_b = _cap(mpn="ALT-CAP")
        comparison = build_parts_comparison(
            part_a,
            part_b,
            datasheet_a=_verified_cap_datasheet(mpn="WRONG-MPN-A"),
            datasheet_b=_verified_cap_datasheet(mpn="WRONG-MPN-B"),
            extract_linked_datasheets=False,
        )
        self.assertFalse(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertFalse(comparison["datasheet_identity"]["part_b"]["verified"])
        self.assertNotEqual(comparison["finding"], FINDING_COMPATIBLE)

    def test_unverified_capacitor_voltage_difference_needs_verification(self):
        comparison = build_parts_comparison(_cap(v="50V"), _cap(v="25V", mpn="ALT"))
        self.assertEqual(comparison["finding"], FINDING_NEEDS_DATA)
        assessments = {row["Attribute"]: row["Assessment"] for row in comparison["rows"]}
        self.assertEqual(assessments.get("Rated voltage"), FINDING_NEEDS_DATA)

    def test_resistor_inductor_diode_families(self):
        for builder, family in (
            (_res, "Resistor"),
            (_ind, "Inductor"),
            (_diode, "Diode / protection"),
        ):
            comparison = build_parts_comparison(builder(), builder(mpn="ALT"))
            self.assertEqual(comparison["family"], family)
            self.assertIn(
                comparison["finding"],
                {FINDING_COMPATIBLE, FINDING_NEEDS_DATA},
            )

    def test_bjt_requires_pinout_before_drop_in_style_compatible(self):
        left = _bjt(pinout="")
        right = _bjt(mpn="ALT", pinout="")
        comparison = build_parts_comparison(left, right)
        self.assertEqual(comparison["family"], "Bipolar transistor")
        # Without pinout evidence, do not treat as fully compatible drop-in style.
        self.assertIn(comparison["finding"], {FINDING_NEEDS_DATA, FINDING_COMPATIBLE})
        if comparison["finding"] == FINDING_COMPATIBLE:
            # Only allowed when profile does not require pinout — assert profile flag.
            from src.component_family_profiles import get_family_profile

            self.assertFalse(get_family_profile("Bipolar transistor").requires_pinout_for_dropin)

    def test_bjt_and_mosfet_pinout_gate(self):
        from src.component_family_profiles import get_family_profile

        for builder, family in ((_bjt, "Bipolar transistor"), (_mosfet, "MOSFET")):
            profile = get_family_profile(family)
            comparison = build_parts_comparison(
                builder(pinout=""),
                builder(mpn="ALT", pinout=""),
            )
            self.assertEqual(comparison["family"], family)
            if profile.requires_pinout_for_dropin:
                self.assertEqual(comparison["finding"], FINDING_NEEDS_DATA)

    def test_mcu_and_fpga_package_alone_not_compatible_claim(self):
        mcu_a = _mcu()
        mcu_b = {
            "manufacturer_part_number": "OTHER-MCU",
            "description": "ARM Cortex-M microcontroller",
            "package": "LQFP-48",
            "pin_count": 48,
        }
        comparison = build_parts_comparison(mcu_a, mcu_b)
        self.assertEqual(comparison["family"], "MCU / processor")
        # Sparse parametric evidence must not become a strong compatible claim.
        self.assertEqual(comparison["finding"], FINDING_NEEDS_DATA)

        fpga = build_parts_comparison(_fpga(), {"description": "Artix-7 FPGA", "package": "CSBGA-236", "pin_count": 236, "manufacturer_part_number": "OTHER"})
        self.assertEqual(fpga["family"], "FPGA / CPLD")
        self.assertEqual(fpga["finding"], FINDING_NEEDS_DATA)

    def test_connector_matrix(self):
        comparison = build_parts_comparison(_connector(), _connector(mpn="ALT"))
        self.assertEqual(comparison["family"], "Connector / electromechanical")
        attrs = {row["Attribute"] for row in comparison["rows"]}
        self.assertTrue(attrs.intersection({"Positions", "Pitch", "Mating style", "Package"}))

    def test_flash_memory_uses_a_memory_specific_comparison_matrix(self):
        comparison = build_parts_comparison(
            {"manufacturer_part_number": "AM29F010B70EC"},
            {"manufacturer_part_number": "SST39SF010A-70-4C-TU"},
        )
        self.assertEqual(comparison["family"], "Flash memory")
        self.assertFalse(comparison["family_mismatch"])
        attributes = {row["Attribute"] for row in comparison["rows"]}
        self.assertTrue(
            {
                "Capacity / organization",
                "Data bus width",
                "Address width",
                "Interface / bus type",
                "Read access time",
                "Chip-enable access time",
                "Output-enable access time",
                "Byte-program time",
                "Sector geometry",
                "Erase behavior",
                "Write / sector protection",
                "Program / erase endurance",
                "Data retention",
                "Package",
                "Pinout / configuration",
                "Operating temperature",
                "Supply voltage",
            }.issubset(attributes)
        )
        self.assertGreaterEqual(len(comparison["rows"]), 20)
        self.assertEqual(comparison["finding"], FINDING_NEEDS_DATA)

    def test_unidentified_candidate_family_is_missing_evidence_not_a_mismatch(self):
        comparison = build_parts_comparison(
            {"manufacturer_part_number": "AM29F010B70EC"},
            {"manufacturer_part_number": "UNLISTED-CANDIDATE"},
        )
        self.assertEqual(comparison["family"], "Flash memory")
        self.assertFalse(comparison["family_mismatch"])
        self.assertNotEqual(comparison["finding"], FINDING_MATERIAL)
        self.assertFalse(any(row["Attribute"] == "Component family" for row in comparison["rows"]))
        self.assertGreater(comparison["counts"]["needs_data"], 0)

    def test_package_dimension_filter_uses_comparison_row_when_lookup_omits_package(self):
        package = _expected_package_for_dimension_evidence(
            {},
            [{
                "Key": "package",
                "Original": "20-LCC (J-Lead)",
                "Candidate": "20-LCC (J-Lead)",
            }],
            value_column="Original",
        )

        self.assertEqual(package, "20-LCC (J-Lead)")

    def test_verified_datasheets_expose_package_dimension_excerpts(self):
        part_a = {
            "manufacturer_part_number": "AM29F010B70EC",
            "manufacturer": "AMD",
            "description": "NOR flash memory",
        }
        part_b = {
            "manufacturer_part_number": "SST39SF010A-70-4C-TU",
            "manufacturer": "Microchip",
            "description": "NOR flash memory",
        }
        datasheet_a = {
            "pages": [{
                "page": 30,
                "document": "AM29F010B datasheet",
                "text": (
                    "AMD AM29F010B70EC package outline dimensions\n"
                    "Body length 20.0 mm\nBody width 8.0 mm\nLead pitch 0.50 mm"
                ),
            }]
        }
        datasheet_b = {
            "pages": [{
                "page": 27,
                "document": "SST39SF010A datasheet",
                "text": (
                    "Microchip SST39SF010A-70-4C-TU package outline dimensions\n"
                    "Body length 13.4 mm\nBody width 8.0 mm\nLead pitch 0.50 mm"
                ),
            }]
        }

        comparison = build_parts_comparison(
            part_a,
            part_b,
            datasheet_a=datasheet_a,
            datasheet_b=datasheet_b,
        )
        dimension_evidence = comparison["package_dimension_evidence"]
        self.assertTrue(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertTrue(comparison["datasheet_identity"]["part_b"]["verified"])
        self.assertIn("20.0 mm", dimension_evidence["part_a"][0]["excerpt"])
        self.assertIn("13.4 mm", dimension_evidence["part_b"][0]["excerpt"])
        self.assertTrue(dimension_evidence["conflicts"])

    def test_family_mismatch_is_material_difference(self):
        comparison = build_parts_comparison(_cap(), _res())
        self.assertTrue(comparison["family_mismatch"])
        self.assertEqual(comparison["finding"], FINDING_MATERIAL)
        family_row = next(row for row in comparison["rows"] if row["Attribute"] == "Component family")
        self.assertEqual(family_row["Assessment"], FINDING_NEEDS_DATA)

    def test_missing_data_never_inferred_as_match(self):
        left = {"description": "Ceramic capacitor", "package": "0603", "manufacturer_part_number": "A"}
        right = {"description": "Ceramic capacitor", "package": "0603", "manufacturer_part_number": "B"}
        comparison = build_parts_comparison(left, right)
        self.assertGreater(comparison["counts"]["needs_data"], 0)
        self.assertNotEqual(comparison["finding"], FINDING_COMPATIBLE)

    def test_public_card_strips_diagnostics(self):
        card = public_part_card(
            {
                "manufacturer_part_number": "X",
                "diagnostic_status_code": "500",
                "provider_health": {"has_verified_data": True},
                "datasheet_url": "https://example.com/d.pdf",
            }
        )
        self.assertEqual(card["mpn"], "X")
        self.assertNotIn("diagnostic_status_code", card)
        self.assertNotIn("provider_health", card)

    def test_submit_debounce(self):
        session = {}
        self.assertTrue(claim_compare_parts_submit(session, "AAA", "BBB", now=100.0))
        self.assertFalse(claim_compare_parts_submit(session, "AAA", "BBB", now=100.5))
        self.assertTrue(claim_compare_parts_submit(session, "AAA", "BBB", now=103.0))

    def test_submit_claim_rejects_a_second_pair_while_first_is_running(self):
        session = {
            "compare_parts_result": {
                "status": "running",
                "part_a": "AAA",
                "part_b": "BBB",
            }
        }
        self.assertFalse(claim_compare_parts_submit(session, "CCC", "DDD", now=103.0))

    def test_pdf_parity_with_user_facing_fields(self):
        from io import BytesIO

        from pypdf import PdfReader

        comparison = build_parts_comparison(_cap(), _cap(v="25V", mpn="ALT"))
        pdf = generate_parts_comparison_pdf(comparison)
        self.assertTrue(pdf.startswith(b"%PDF"))
        reader = PdfReader(BytesIO(pdf))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
        self.assertIn(comparison["finding"], text)
        self.assertIn("Part A", text)
        self.assertIn("Part B", text)
        self.assertNotIn("CompareMode", text)
        self.assertNotIn("ValueRole", text)

    def test_compare_parts_uses_verified_datasheet_pdf_over_product_page_for_fields(self):
        from src.datasheet_comparison import verify_datasheet_identity

        mpn_a = "ATF16V8B-15JU"
        mpn_b = "ATF16V8B-10JU"

        def evidence_for(mpn):
            product_page = {
                "available": True,
                "source_type": "authorized_distributor_api",
                "source_name": "DigiKey exact product listing",
                "final_url": f"https://www.digikey.com/en/products/detail/microchip-technology/ATF16V8B/{mpn}",
                "source_url": f"https://www.digikey.com/en/products/detail/microchip-technology/ATF16V8B/{mpn}",
                "pages": [{
                    "page": "DigiKey product listing",
                    "document": "DigiKey product listing",
                    "text": f"Manufacturer: Microchip Technology\nModel: {mpn}",
                }],
            }
            datasheet_pdf = {
                "available": True,
                "source_type": "datasheet_pdf",
                "source_name": "Microchip ATF16V8B datasheet",
                "final_url": "https://example.com/atf16v8b.pdf",
                "pages": [
                    {
                        "page": 1,
                        "text": (
                            "Atmel ATF16V8B, ATF16V8BQ, and ATF16V8BQL\n"
                            "Industrial\n"
                            "Operating Temperature (Ambient) -40oC to +85oC\n"
                            "VCC Power Supply 5.0V\uf020\uf0b1 10%"
                        ),
                    },
                    {
                        "page": 6,
                        "text": (
                            "3.5 AC Characteristics\n"
                            "Table 3-4. AC Characteristics\n"
                            "Symbol Parameter\n"
                            "-10 -15\n"
                            "UnitsMin Max Min Max\n"
                            "tPD\n"
                            "Input or Feedback to\n"
                            "Non-Registered Output 8 outputs switching 3 10 3 15 ns\n"
                            "tCF Clock to Feedback 6 8 ns\n"
                            "Note 1. Timing measurement reference is 1.5V. "
                            "Input AC driving levels are 0.0V 3.0V."
                        ),
                    },
                ],
            }
            return {
                "sources": [{
                    "source": "linked_datasheet",
                    "source_type": "manufacturer_or_supplier_datasheet",
                    "status": "available",
                    "identity_verified": False,
                    "url": "https://example.com/atf16v8b.pdf",
                }],
                "documents": [product_page, datasheet_pdf],
                "verified_documents": [product_page],
                "primary_document": product_page,
                "identity": verify_datasheet_identity(
                    datasheet_pdf, manufacturer="Microchip Technology", mpn=mpn
                ),
            }

        evidence = {mpn: evidence_for(mpn) for mpn in (mpn_a, mpn_b)}
        self.assertFalse(evidence[mpn_a]["identity"]["verified"])
        self.assertFalse(evidence[mpn_b]["identity"]["verified"])
        part_a = {
            "manufacturer_part_number": mpn_a,
            "manufacturer": "Microchip Technology",
            "description": "ATF16V8B programmable logic device",
            "package": "20-LCC (J-Lead)",
            "pin_count": 20,
            "logic_resources": 8,
        }
        part_b = {**part_a, "manufacturer_part_number": mpn_b}

        with patch(
            "src.compare_evidence_search.gather_part_evidence",
            side_effect=lambda **kwargs: evidence[kwargs["mpn"]],
        ):
            comparison = build_parts_comparison(
                part_a,
                part_b,
                extract_linked_datasheets=True,
            )

        row = next(
            row for row in comparison["rows"]
            if row["Attribute"] == "Maximum propagation delay (tPD)"
        )
        self.assertTrue(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertTrue(comparison["datasheet_identity"]["part_b"]["verified"])
        self.assertIn(
            "links to this Microchip Technology ATF16V8B family datasheet",
            comparison["datasheet_identity"]["part_a"]["reason"],
        )
        for part_key, expected_max in (("Part A", "15"), ("Part B", "10")):
            self.assertIn(f"Maximum {expected_max} ns", row[part_key])
            self.assertIn("8 outputs switching", row[part_key])
            self.assertIn("VCC=5.0V ±10%", row[part_key])
            self.assertIn("industrial TA=-40°C to +85°C", row[part_key])
            self.assertIn("timing reference=1.5V", row[part_key])
            self.assertIn("input AC levels=0.0V to 3.0V", row[part_key])
        self.assertIn(
            "family datasheet linked from verified exact-MPN product record",
            row["Evidence"],
        )
        self.assertEqual(row["Assessment"], FINDING_MATERIAL)

    def test_siemens_ertec_asic_codes_use_official_identity_verified_datasheets(self):
        from src.compare_evidence_search import (
            PROVIDER_AVAILABLE,
            _SIEMENS_ERTEC_200P_DATASHEET_URLS,
            _manufacturer_product_candidates,
            gather_part_evidence,
        )

        expected = {
            "6ES7195-0BH02-0XA0": "https://cache.industry.siemens.com/dl/files/249/109782249/att_1033708/v1/DataSheet_ERTEC200P-2_V1_0.pdf",
            "6ES7195-0BH03-0XA0": "https://cache.industry.siemens.com/dl/files/047/109827047/att_1164660/v1/Datasheet_ERTEC200P-3_V1_0.pdf",
        }
        for mpn, official_url in expected.items():
            self.assertEqual(_SIEMENS_ERTEC_200P_DATASHEET_URLS[mpn], official_url)
            self.assertEqual(
                _manufacturer_product_candidates(manufacturer="Siemens", mpn=mpn),
                [("manufacturer_pdf", official_url)],
            )
            pdf_doc = {
                "available": True,
                "pages": [{
                    "page": 1,
                    "text": f"Siemens AG ERTEC 200P Data Sheet {mpn}",
                }],
                "final_url": official_url,
                "source_url": official_url,
            }
            with (
                patch(
                    "src.compare_evidence_search._fetch_public_https",
                    return_value=(PROVIDER_AVAILABLE, b"%PDF-1.7 test", official_url),
                ),
                patch(
                    "src.datasheet_comparison._parse_datasheet_pdf",
                    return_value=pdf_doc,
                ),
                patch(
                    "src.compare_evidence_search._try_digikey_api_exact_mpn",
                    return_value=(
                        {
                            "source": "DigiKey",
                            "source_type": "authorized_distributor_api_lookup",
                            "status": "not_configured",
                            "identity_verified": False,
                        },
                        None,
                    ),
                ),
                patch(
                    "src.compare_evidence_search._aggregator_listing_candidates",
                    return_value=[],
                ),
            ):
                evidence = gather_part_evidence(
                    mpn=mpn,
                    manufacturer="Siemens",
                    probe_distributor_pages=False,
                )
            self.assertTrue(evidence["identity"]["verified"])
            self.assertEqual(evidence["primary_document"]["source_type"], "manufacturer_pdf")
            self.assertEqual(evidence["primary_document"]["final_url"], official_url)
            manufacturer_source = next(
                source for source in evidence["sources"]
                if source["source_type"] == "manufacturer_pdf"
            )
            self.assertTrue(manufacturer_source["identity_verified"])

    def test_parser_scans_138_page_siemens_datasheet_order_code_at_page_129(self):
        from types import SimpleNamespace

        from src.datasheet_comparison import _parse_datasheet_pdf, verify_datasheet_identity

        mpn = "6ES7195-0BH03-0XA0"

        class FakePage:
            def __init__(self, text):
                self.text = text

            def extract_text(self):
                return self.text

        page_texts = ["General technical information"] * 128
        page_texts.append(f"Ordering information\nSiemens AG\nOrder code {mpn}")
        page_texts.extend(["Additional notes"] * 9)
        reader = SimpleNamespace(pages=[FakePage(text) for text in page_texts])

        with patch("pypdf.PdfReader", return_value=reader):
            document = _parse_datasheet_pdf(b"%PDF-1.7 test", "https://example.com/siemens.pdf")

        self.assertEqual(document["document_page_count"], 138)
        self.assertEqual(document["pages_examined"], 138)
        self.assertFalse(document["page_cap_applied"])
        self.assertTrue(document["search_complete"])
        self.assertTrue(
            verify_datasheet_identity(document, manufacturer="Siemens", mpn=mpn)["verified"]
        )

    def test_unresolved_supplier_lookup_can_use_exact_manufacturer_asic_datasheets(self):
        urls = {
            "6ES7195-0BH02-0XA0": "https://cache.industry.siemens.com/dl/files/249/109782249/att_1033708/v1/DataSheet_ERTEC200P-2_V1_0.pdf",
            "6ES7195-0BH03-0XA0": "https://cache.industry.siemens.com/dl/files/047/109827047/att_1164660/v1/Datasheet_ERTEC200P-3_V1_0.pdf",
        }
        lookup_record = {
            "identity_status": "unresolved",
            "identity_verified": False,
            "identity_gap": "Could not verify the supplier record as Siemens.",
            "manufacturer": "",
            "description": "Unverified supplier description",
            "package": "Unverified package",
            "voltage_range": "Unverified voltage",
            "supplier_data_verified": False,
        }
        evidence_queries = []

        def evidence_for(**kwargs):
            evidence_queries.append(kwargs)
            mpn = kwargs["mpn"]
            step = "2" if mpn.endswith("BH02-0XA0") else "3"
            pdf = {
                "available": True,
                "source_type": "manufacturer_pdf",
                "source_name": "Siemens official datasheet",
                "final_url": urls[mpn],
                "pages": [{
                    "page": 1,
                    "text": (
                        f"Siemens AG {mpn}\n"
                        "Application-Specific Integrated Circuit\n"
                        f"ASIC function: PROFINET IO ERTEC 200P-{step}"
                    ),
                }],
            }
            return {
                "sources": [{
                    "source": "Siemens",
                    "source_type": "manufacturer_pdf",
                    "status": "available",
                    "identity_verified": True,
                    "url": urls[mpn],
                }],
                "documents": [pdf],
                "verified_documents": [pdf],
                "primary_document": pdf,
            }

        with (
            patch("src.parts_compare.lookup_part_for_compare", return_value=lookup_record),
            patch("src.compare_evidence_search.gather_part_evidence", side_effect=evidence_for),
        ):
            result = run_compare_parts(
                "6ES7195-0BH02-0XA0",
                "6ES7195-0BH03-0XA0",
                manufacturer_a="Siemens",
                manufacturer_b="Siemens",
            )

        comparison = result["comparison"]
        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["identity_blocked"])
        self.assertEqual(comparison["family"], "ASIC / custom IC")
        self.assertTrue(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertTrue(comparison["datasheet_identity"]["part_b"]["verified"])
        function_row = next(
            row for row in comparison["rows"]
            if row["Attribute"] == "Function / implementation"
        )
        self.assertIn("PROFINET IO ERTEC 200P-2", function_row["Part A"])
        self.assertIn("PROFINET IO ERTEC 200P-3", function_row["Part B"])
        self.assertTrue(all(query["manufacturer"] == "Siemens" for query in evidence_queries))
        self.assertTrue(all(not query["datasheet_url"] for query in evidence_queries))
        self.assertTrue(all(
            "package" not in query["supplier_record"]
            and "voltage_range" not in query["supplier_record"]
            for query in evidence_queries
        ))

    def test_digikey_api_lookup_binds_linked_atf16v8b_family_datasheet(self):
        from src.parts_compare import _comparison_document

        mpn = "ATF16V8B-15JU"
        pdf_url = "https://example.com/atf16v8b.pdf"
        family_pdf = {
            "available": True,
            "source_type": "datasheet_pdf",
            "source_name": "Microchip ATF16V8B family datasheet",
            "final_url": pdf_url,
            "pages": [{
                "page": 6,
                "text": "Atmel ATF16V8B, ATF16V8BQL family datasheet",
            }],
        }
        exact_record = {
            "available": True,
            "source_type": "authorized_distributor_api",
            "source_name": "DigiKey",
            "final_url": "https://www.digikey.com/en/products/detail/microchip-technology/ATF16V8B-15JU/1118925",
            "pages": [{
                "page": 1,
                "text": f"Manufacturer: Microchip Technology\nModel: {mpn}",
            }],
        }
        evidence = {
            "sources": [{
                "source": "linked_datasheet",
                "source_type": "manufacturer_or_supplier_datasheet",
                "status": "available",
                "url": pdf_url,
            }],
            "documents": [family_pdf],
            "verified_documents": [exact_record],
        }
        part = {
            "manufacturer_part_number": mpn,
            "manufacturer": "Microchip Technology",
        }

        with patch(
            "src.compare_evidence_search.gather_part_evidence",
            return_value=evidence,
        ):
            document = _comparison_document(
                part,
                None,
                extract_linked=True,
                mpn=mpn,
            )

        self.assertEqual(document["source_type"], "datasheet_pdf")
        self.assertEqual(
            document["identity_binding"]["exact_part_source_type"],
            "authorized_distributor_api",
        )

    def test_microchip_official_atf16v8b_datasheet_supplies_grade_and_conditions(self):
        from src.compare_evidence_search import _manufacturer_product_candidates

        official_pdf_url = (
            "https://ww1.microchip.com/downloads/en/DeviceDoc/"
            "Atmel-0364-PLD-ATF16V8B-8BQ-8BQL-Datasheet.pdf"
        )
        mpn_a = "ATF16V8B-15JU"
        mpn_b = "ATF16V8B-10JU"
        candidates = _manufacturer_product_candidates(
            manufacturer="Microchip Technology Inc.",
            mpn=mpn_a,
        )
        self.assertIn(("manufacturer_pdf", official_pdf_url), candidates)

        # These excerpts match pypdf's text extraction from the official PDF.
        family_pdf = {
            "available": True,
            "source_type": "manufacturer_pdf",
            "source_name": "Microchip ATF16V8B family datasheet",
            "final_url": official_pdf_url,
            "pages": [
                {
                    "page": 1,
                    "document": "Microchip ATF16V8B family datasheet",
                    "text": (
                        "Atmel-0364K-PLD-ATF16V8B-8BQ-8BQL-Datasheet_072014\n"
                        "The Atmel® ATF16V8B(QL) is a high-performance CMOS "
                        "Electrically-Erasable Programmable Logic Device. All "
                        "speed ranges are specified over the full 5.0V "
                        "\uf0b1 10% range for industrial temperature range."
                    ),
                },
                {
                    "page": 4,
                    "document": "Microchip ATF16V8B family datasheet",
                    "text": (
                        "3.3 DC and AC Operating Conditions\n"
                        "Industrial\n"
                        "Operating Temperature (Ambient) -40oC to +85oC\n"
                        "VCC Power Supply 5.0V\uf020\uf0b1 10%"
                    ),
                },
                {
                    "page": 6,
                    "document": "Microchip ATF16V8B family datasheet",
                    "text": (
                        "3.5 AC Characteristics\n"
                        "Table 3-4. AC Characteristics (1)\n"
                        "Symbol Parameter\n"
                        "-10 -15\n"
                        "UnitsMin Max Min Max\n"
                        "tPD\n"
                        "Input or Feedback to\n"
                        "Non-Registered Output 8 outputs switching 3 10 3 15 ns\n"
                        "Note 1. Timing measurement reference is 1.5V. "
                        "Input AC driving levels are 0.0V 3.0V, unless otherwise specified."
                    ),
                },
            ],
        }

        def evidence_for(mpn):
            exact_record = {
                "available": True,
                "source_type": "authorized_distributor_api",
                "source_name": "DigiKey exact product listing",
                "final_url": (
                    "https://www.digikey.com/en/products/detail/"
                    f"microchip-technology/atf16v8b/{mpn}"
                ),
                "pages": [
                    {
                        "page": "DigiKey product listing",
                        "document": "DigiKey product listing",
                        "text": (
                            "Manufacturer: Microchip Technology Inc.\n"
                            f"Model: {mpn}"
                        ),
                    }
                ],
            }
            return {
                "sources": [
                    {
                        "source": "Microchip",
                        "source_type": "manufacturer_pdf",
                        "status": "available",
                        "url": official_pdf_url,
                    }
                ],
                "documents": [family_pdf, exact_record],
                "verified_documents": [exact_record],
                "primary_document": exact_record,
            }

        part_a = {
            "manufacturer_part_number": mpn_a,
            "manufacturer": "Microchip Technology Inc.",
            "description": "ATF16V8B electrically erasable programmable logic device",
            "logic_resources": 8,
            "package": "20-lead PLCC",
        }
        part_b = {**part_a, "manufacturer_part_number": mpn_b}
        with patch(
            "src.compare_evidence_search.gather_part_evidence",
            side_effect=lambda **kwargs: evidence_for(kwargs["mpn"]),
        ):
            comparison = build_parts_comparison(
                part_a,
                part_b,
                extract_linked_datasheets=True,
            )

        self.assertTrue(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertTrue(comparison["datasheet_identity"]["part_b"]["verified"])
        row = next(
            row for row in comparison["rows"]
            if row["Attribute"] == "Maximum propagation delay (tPD)"
        )
        self.assertIn("Maximum 15 ns", row["Part A"])
        self.assertIn("Maximum 10 ns", row["Part B"])
        self.assertIn("8 outputs switching", row["Test condition"])
        self.assertIn("5.0V ±10%", row["Test condition"])
        self.assertIn("-40°C to +85°C", row["Test condition"])
        self.assertIn("timing reference=1.5V", row["Test condition"])
        self.assertIn("input AC levels=0.0V to 3.0V", row["Test condition"])

    def test_compare_parts_fetches_linked_family_pdf_missing_from_gathered_documents(self):
        mpn_a = "ATF16V8B-15JU"
        mpn_b = "ATF16V8B-10JU"
        pdf_url = "https://example.com/atf16v8b-family.pdf"
        family_pdf = {
            "available": True,
            "source_type": "datasheet_pdf",
            "source_name": "Microchip ATF16V8B family datasheet",
            "final_url": pdf_url,
            "pages": [
                {
                    "page": 1,
                    "text": (
                        "Atmel ATF16V8B, ATF16V8BQ, and ATF16V8BQL\n"
                        "Industrial\n"
                        "Operating Temperature (Ambient) -40oC to +85oC\n"
                        "VCC Power Supply 5.0V\uf020\uf0b1 10%"
                    ),
                },
                {
                    "page": 6,
                    "text": (
                        "3.5 AC Characteristics\n"
                        "Table 3-4. AC Characteristics\n"
                        "Symbol Parameter\n"
                        "-10 -15\n"
                        "UnitsMin Max Min Max\n"
                        "tPD\n"
                        "Input or Feedback to\n"
                        "Non-Registered Output 8 outputs switching 3 10 3 15 ns\n"
                        "tCF Clock to Feedback 6 8 ns\n"
                        "Note 1. Timing measurement reference is 1.5V. "
                        "Input AC driving levels are 0.0V 3.0V."
                    ),
                },
            ],
        }

        def evidence_for(mpn):
            exact_record = {
                "available": True,
                "source_type": "authorized_distributor_api",
                "source_name": "DigiKey exact product listing",
                "final_url": (
                    "https://www.digikey.com/en/products/detail/"
                    f"microchip-technology/ATF16V8B/{mpn}"
                ),
                "pages": [{
                    "page": "DigiKey product listing",
                    "document": "DigiKey product listing",
                    "text": f"Manufacturer: Microchip Technology\nModel: {mpn}",
                }],
            }
            return {
                "sources": [{
                    "source": "linked_datasheet",
                    "source_type": "manufacturer_or_supplier_datasheet",
                    "status": "available",
                    "identity_verified": False,
                    "url": pdf_url,
                }],
                # Reproduce the live gap: the PDF is linked as a source, but
                # only the exact catalog record reached the document list.
                "documents": [exact_record],
                "verified_documents": [exact_record],
                "primary_document": exact_record,
            }

        part_a = {
            "manufacturer_part_number": mpn_a,
            "manufacturer": "Microchip Technology",
            "description": "ATF16V8B programmable logic device",
            "package": "20-LCC (J-Lead)",
            "pin_count": 20,
            "logic_resources": 8,
        }
        part_b = {**part_a, "manufacturer_part_number": mpn_b}

        with patch(
            "src.compare_evidence_search.gather_part_evidence",
            side_effect=lambda **kwargs: evidence_for(kwargs["mpn"]),
        ), patch(
            "src.datasheet_comparison.extract_datasheet_text",
            return_value=family_pdf,
        ) as fetch_pdf:
            comparison = build_parts_comparison(
                part_a,
                part_b,
                extract_linked_datasheets=True,
            )

        row = next(
            row for row in comparison["rows"]
            if row["Attribute"] == "Maximum propagation delay (tPD)"
        )
        self.assertEqual(fetch_pdf.call_count, 2)
        self.assertTrue(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertTrue(comparison["datasheet_identity"]["part_b"]["verified"])
        self.assertIn("Maximum 15 ns", row["Part A"])
        self.assertIn("Maximum 10 ns", row["Part B"])
        self.assertIn("8 outputs switching", row["Part A"])
        self.assertIn("8 outputs switching", row["Part B"])

    def test_atf16v8b_family_datasheet_requires_verified_exact_part_record(self):
        from src.datasheet_comparison import verify_datasheet_identity

        pdf_url = "https://example.com/atf16v8b.pdf"
        family_pdf = {
            "available": True,
            "source_type": "datasheet_pdf",
            "source_name": "Microchip ATF16V8B datasheet",
            "final_url": pdf_url,
            "pages": [{
                "page": 6,
                "text": (
                    "Atmel ATF16V8B, ATF16V8BQ, and ATF16V8BQL\n"
                    "tPD Input or Feedback to Non-Registered Output "
                    "8 outputs switching 3 10 3 15 ns"
                ),
            }],
        }
        evidence_by_mpn = {}
        for mpn in ("ATF16V8B-15JU", "ATF16V8B-10JU"):
            evidence_by_mpn[mpn] = {
                "sources": [{
                    "source": "linked_datasheet",
                    "source_type": "manufacturer_or_supplier_datasheet",
                    "status": "available",
                    "identity_verified": False,
                    "url": pdf_url,
                }],
                "documents": [family_pdf],
                "verified_documents": [],
                "primary_document": family_pdf,
                "identity": verify_datasheet_identity(
                    family_pdf, manufacturer="Microchip Technology", mpn=mpn
                ),
            }
        part_a = {
            "manufacturer_part_number": "ATF16V8B-15JU",
            "manufacturer": "Microchip Technology",
            "description": "ATF16V8B programmable logic device",
            "package": "20-LCC (J-Lead)",
            "pin_count": 20,
            "logic_resources": 8,
            "datasheet_url": pdf_url,
        }
        part_b = {**part_a, "manufacturer_part_number": "ATF16V8B-10JU"}
        with patch(
            "src.compare_evidence_search.gather_part_evidence",
            side_effect=lambda **kwargs: evidence_by_mpn[kwargs["mpn"]],
        ):
            comparison = build_parts_comparison(
                part_a,
                part_b,
                extract_linked_datasheets=True,
            )
        row = next(
            row for row in comparison["rows"]
            if row["Attribute"] == "Maximum propagation delay (tPD)"
        )
        self.assertFalse(comparison["datasheet_identity"]["part_a"]["verified"])
        self.assertNotIn("Maximum 15 ns", row["Part A"])
        self.assertNotIn("Maximum 10 ns", row["Part B"])
        self.assertNotIn(
            "family datasheet linked from verified exact-MPN product record",
            row["Evidence"],
        )

    def test_run_compare_parts_uses_lookup(self):
        empty_evidence = {
            "sources": [],
            "documents": [],
            "verified_documents": [],
            "primary_document": None,
            "identity": {
                "attached": False,
                "verified": False,
                "mpn_verified": False,
                "manufacturer_verified": False,
                "reason": "No datasheet was attached for this part.",
            },
        }
        with (
            patch("src.parts_compare.lookup_part_for_compare", side_effect=[_cap(), _cap(mpn="ALT")]),
            patch("src.compare_evidence_search.gather_part_evidence", return_value=empty_evidence),
        ):
            result = run_compare_parts("C0603C104K5RACTU", "ALT")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["comparison"]["family"], "Capacitor")

    def test_run_compare_parts_keeps_fail_closed_matrix_when_both_lookups_miss(self):
        empty_evidence = {
            "sources": [],
            "documents": [],
            "verified_documents": [],
            "primary_document": None,
            "identity": {
                "attached": False,
                "verified": False,
                "mpn_verified": False,
                "manufacturer_verified": False,
                "reason": "No datasheet was attached for this part.",
            },
        }
        with (
            patch("src.parts_compare.lookup_part_for_compare", return_value={}),
            patch("src.compare_evidence_search.gather_part_evidence", return_value=empty_evidence),
        ):
            result = run_compare_parts(
                "LM358DR",
                "NE555P",
                extract_linked_datasheets=False,
            )
        comparison = result.get("comparison")
        self.assertEqual(result["status"], "failed")
        self.assertIn("does not infer compatibility", result["error"])
        self.assertIsInstance(comparison, dict)
        self.assertTrue(comparison["rows"])
        self.assertEqual(
            sum(value for key, value in comparison["counts"].items() if key != "breakdown"),
            len(comparison["rows"]),
        )
        self.assertTrue(
            all(FINDING_NEEDS_DATA == row["Assessment"] for row in comparison["rows"])
        )

    def test_unresolved_asic_identity_shows_blank_asic_matrix_without_supplier_values(self):
        unresolved = {
            "identity_status": "unresolved",
            "identity_gap": "Could not verify this part as Siemens.",
            "manufacturer": "",
            "supplier_data_verified": False,
        }
        with patch("src.parts_compare.lookup_part_for_compare", return_value=unresolved):
            result = run_compare_parts(
                "6ES7195-0BH02-0XA0",
                "6ES7195-0BH03-0XA0",
                manufacturer_a="Siemens",
                manufacturer_b="Siemens",
                extract_linked_datasheets=False,
            )

        comparison = result["comparison"]
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["identity_blocked"])
        self.assertEqual(comparison["family"], "ASIC / custom IC")
        self.assertEqual(comparison["finding"], FINDING_NEEDS_VERIFICATION)
        self.assertGreater(len(comparison["rows"]), 0)
        self.assertEqual(comparison["counts"]["compatible"], 0)
        self.assertEqual(comparison["counts"]["needs_data"], len(comparison["rows"]))
        self.assertIn("Function / implementation", {
            row["Attribute"] for row in comparison["rows"]
        })
        self.assertIn("Pinout / configuration compatibility", {
            row["Attribute"] for row in comparison["rows"]
        })
        self.assertTrue(all(
            row["Assessment"] == FINDING_NEEDS_VERIFICATION
            and "Manufacturer identity is unresolved" in row["Evidence"]
            for row in comparison["rows"]
        ))
        self.assertTrue(all(
            row["Part A"] == "Not stated in retrieved evidence"
            and row["Part B"] == "Not stated in retrieved evidence"
            for row in comparison["rows"]
        ))

    def test_run_compare_parts_many_builds_a_third_column_and_retrieves_once(self):
        empty_evidence = {
            "sources": [],
            "documents": [],
            "verified_documents": [],
            "primary_document": None,
            "identity": {
                "attached": False,
                "verified": False,
                "mpn_verified": False,
                "manufacturer_verified": False,
                "reason": "No datasheet was attached for this part.",
            },
        }
        with (
            patch(
                "src.parts_compare.lookup_part_for_compare",
                side_effect=lambda mpn: {
                    "C0603C104K5RACTU": _cap(),
                    "ALT-B": _cap(mpn="ALT-B"),
                    "ALT-C": _cap(v="25V", mpn="ALT-C"),
                }[mpn],
            ) as lookup,
            patch("src.compare_evidence_search.gather_part_evidence", return_value=empty_evidence) as gather,
        ):
            result = run_compare_parts_many(["C0603C104K5RACTU", "ALT-B", "ALT-C"])

        comparison = result["comparison"]
        voltage = next(row for row in comparison["rows"] if row["Attribute"] == "Rated voltage")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["part_numbers"], ["C0603C104K5RACTU", "ALT-B", "ALT-C"])
        self.assertEqual(comparison["part_c"]["mpn"], "ALT-C")
        self.assertEqual(voltage["Part A"], "50V")
        self.assertEqual(voltage["Part B"], "50V")
        self.assertEqual(voltage["Part C"], "25V")
        self.assertIn("Part C:", voltage["Assessment"])
        self.assertEqual(lookup.call_count, 3)
        # Resolve each entered part once. Part A is shared by both comparisons,
        # so searching its linked evidence again for Part C only adds latency.
        self.assertEqual(gather.call_count, 3)

    def test_run_compare_parts_many_retrieves_each_part_concurrently_in_input_order(self):
        barrier = Barrier(2)
        empty_evidence = {
            "sources": [],
            "documents": [],
            "verified_documents": [],
            "primary_document": None,
            "identity": {
                "attached": False,
                "verified": False,
                "mpn_verified": False,
                "manufacturer_verified": False,
                "reason": "No datasheet was attached for this part.",
            },
        }

        def lookup(mpn):
            barrier.wait(timeout=2)
            return _cap(mpn=mpn)

        with (
            patch("src.parts_compare.lookup_part_for_compare", side_effect=lookup) as lookup_mock,
            patch("src.compare_evidence_search.gather_part_evidence", return_value=empty_evidence),
        ):
            result = run_compare_parts_many(["BASE", "CANDIDATE"])

        self.assertEqual(lookup_mock.call_count, 2)
        self.assertEqual(result["part_numbers"], ["BASE", "CANDIDATE"])
        self.assertEqual(result["comparison"]["part_a"]["mpn"], "BASE")
        self.assertEqual(result["comparison"]["part_b"]["mpn"], "CANDIDATE")

    def test_run_compare_parts_many_keeps_fail_closed_matrix_when_all_lookups_miss(self):
        empty_evidence = {
            "sources": [],
            "documents": [],
            "verified_documents": [],
            "primary_document": None,
            "identity": {
                "attached": False,
                "verified": False,
                "mpn_verified": False,
                "manufacturer_verified": False,
                "reason": "No datasheet was attached for this part.",
            },
        }
        with (
            patch("src.parts_compare.lookup_part_for_compare", return_value={}) as lookup,
            patch("src.compare_evidence_search.gather_part_evidence", return_value=empty_evidence),
        ):
            result = run_compare_parts_many(
                ["LM358DR", "NE555P"],
                extract_linked_datasheets=False,
            )

        comparison = result.get("comparison")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["part_numbers"], ["LM358DR", "NE555P"])
        self.assertIn("does not infer compatibility", result["error"])
        self.assertIsInstance(comparison, dict)
        self.assertEqual(comparison["part_a"]["mpn"], "LM358DR")
        self.assertEqual(comparison["part_b"]["mpn"], "NE555P")
        self.assertTrue(comparison["rows"])
        self.assertEqual(
            sum(value for key, value in comparison["counts"].items() if key != "breakdown"),
            len(comparison["rows"]),
        )
        self.assertTrue(
            all(FINDING_NEEDS_DATA in row["Assessment"] for row in comparison["rows"])
        )
        self.assertEqual(lookup.call_count, 2)

    def test_run_compare_parts_many_rejects_duplicates_and_more_than_three(self):
        with patch("src.parts_compare.lookup_part_for_compare") as lookup:
            duplicate = run_compare_parts_many(["abc", " ABC "])
            too_many = run_compare_parts_many(["a", "b", "c", "d"])
        self.assertEqual(duplicate["status"], "failed")
        self.assertIn("different", duplicate["error"])
        self.assertEqual(too_many["status"], "failed")
        self.assertIn("up to three", too_many["error"])
        lookup.assert_not_called()

    def test_map_status_helpers(self):
        self.assertEqual(map_status_to_assessment("Match"), FINDING_COMPATIBLE)
        self.assertEqual(map_status_to_assessment("Different"), FINDING_NEEDS_DATA)
        self.assertEqual(map_status_to_assessment("Needs data"), FINDING_NEEDS_DATA)
        self.assertEqual(
            derive_overall_finding(
                matches=0,
                differences=0,
                needs_data=5,
                evidence_status="incomplete",
                family_mismatch=False,
                requires_pinout_for_dropin=False,
                pinout_matched=False,
            ),
            FINDING_NEEDS_DATA,
        )


class ComparePartsUiWiringTests(unittest.TestCase):
    def test_next_compare_ui_displays_the_full_family_label(self):
        root = Path(__file__).resolve().parents[1]
        page = (root / "apps" / "web" / "src" / "app" / "compare-parts" / "page.tsx").read_text(encoding="utf-8")
        self.assertIn("result?.family_display_name", page)

    def test_authenticated_compare_page_submits_background_job_and_polls_it(self):
        root = Path(__file__).resolve().parents[1]
        page = (root / "src" / "pages" / "compare_parts.py").read_text(encoding="utf-8")
        self.assertIn("submit_compare_parts(", page)
        self.assertIn("_render_compare_parts_job_status()", page)
        self.assertIn("@st.fragment(run_every=\"1s\")", page)
        self.assertIn("COMPARE_PARTS_FUTURE_KEY", page)
        self.assertNotIn("result = run_compare_parts(", page)
        self.assertIn('"bytes": payload', page)

    def test_background_compare_submit_returns_without_running_the_search_inline(self):
        from src.parts_compare import submit_compare_parts_many

        future = object()
        with patch(
            "src.parts_compare._COMPARE_PARTS_EXECUTOR.submit",
            return_value=future,
        ) as submit:
            returned = submit_compare_parts_many(["LM358DR", "NE555P"])
        self.assertIs(returned, future)
        args, kwargs = submit.call_args
        self.assertEqual(args[1], ["LM358DR", "NE555P"])
        self.assertEqual(kwargs, {})

    def test_nav_and_runtime_wire_compare_parts(self):
        root = Path(__file__).resolve().parents[1]
        shell = (root / "src" / "ui" / "unified_shell.py").read_text(encoding="utf-8")
        runtime = (root / "src" / "authenticated_runtime.py").read_text(encoding="utf-8")
        page = (root / "src" / "pages" / "compare_parts.py").read_text(encoding="utf-8")
        self.assertIn('"Compare Parts"', shell)
        self.assertIn('"Compare Parts"', runtime)
        self.assertIn("render_compare_live", runtime)
        self.assertIn("compare_parts_form", page)
        self.assertIn("cadivor_comparison_matrix_dataframe", page)
        self.assertIn("user_may_view_comparison_diagnostics", page)
        self.assertTrue(user_may_view_comparison_diagnostics(is_admin=True))
        self.assertFalse(user_may_view_comparison_diagnostics(is_admin=False, role="engineer"))

    def test_compare_parts_page_wires_exact_mpn_datasheet_upload(self):
        root = Path(__file__).resolve().parents[1]
        page = (root / "src" / "pages" / "compare_parts.py").read_text(encoding="utf-8")
        self.assertIn("Optional: upload exact-MPN datasheet", page)
        self.assertIn('COMPARE_PARTS_DATASHEET_A_KEY = "compare_parts_datasheet_a"', page)
        self.assertIn('COMPARE_PARTS_DATASHEET_B_KEY = "compare_parts_datasheet_b"', page)
        self.assertIn("key=COMPARE_PARTS_DATASHEET_A_KEY", page)
        self.assertIn("key=COMPARE_PARTS_DATASHEET_B_KEY", page)
        self.assertIn("datasheet_uploads=", page)
        self.assertIn("access_blockers", page)

    def test_compare_page_discloses_pdf_extraction_coverage_in_both_modes(self):
        root = Path(__file__).resolve().parents[1]
        page = (root / "apps" / "web" / "src" / "app" / "compare-parts" / "page.tsx").read_text(encoding="utf-8")
        helper = (root / "apps" / "web" / "src" / "lib" / "multiCompare.ts").read_text(encoding="utf-8")
        self.assertIn("datasheet_extraction_coverage", page)
        self.assertIn("coverage?.summary", page)
        self.assertIn("record.extractionCoverage", page)
        self.assertIn("datasheet_extraction_coverage", helper)

    def test_approved_compare_page_wires_the_add_part_slot(self):
        root = Path(__file__).resolve().parents[1]
        pages = (root / "src" / "ui" / "approved_pages.py").read_text(encoding="utf-8")
        renderer = pages.split("def render_compare_live", 1)[1].split(
            "def render_datasheet_live", 1
        )[0]
        finder = pages.split("def render_replacement_search", 1)[1].split(
            "def render_compare_live", 1
        )[0]
        self.assertIn('"＋ Add part"', renderer)
        self.assertIn('st.text_input("Part C"', renderer)
        self.assertIn("submit_compare_parts_many(", renderer)
        self.assertIn("cadivor_compare_future", renderer)
        self.assertIn("_render_compare_parts_job_status()", renderer)
        self.assertIn('"Add to comparison"', finder)
        self.assertIn("<h3>Compare up to 3 parts</h3>", finder)
        self.assertIn('"Compare part numbers manually"', finder)
        self.assertIn('st.session_state["cadivor_compare_part_b"] = candidate_b', finder)
        self.assertIn('st.session_state["cadivor_compare_part_c"] = candidate_c', finder)
        self.assertIn('st.session_state["cadivor_compare_pending_handoff"] = {', finder)
        self.assertIn('"auto_run": True', finder)

    def test_approved_compare_hides_unused_part_and_row_assessment_copy(self):
        root = Path(__file__).resolve().parents[1]
        pages = (root / "src" / "ui" / "approved_pages.py").read_text(encoding="utf-8")
        renderer = pages.split("def render_compare_live", 1)[1].split(
            "def render_datasheet_live", 1
        )[0]
        self.assertIn('has_part_c = bool(str(part_c or "").strip())', renderer)
        self.assertIn("if has_part_c:", renderer)
        self.assertIn("card_cols = st.columns(len(card_specs), gap=\"small\")", renderer)
        self.assertNotIn("Add a third part", renderer)
        self.assertNotIn("Add a part</h3>", renderer)
        self.assertNotIn("_esc(assessment)", renderer)
        self.assertIn("Enter Part A and Part B manufacturer part numbers to compare.", renderer)

    def test_user_facing_projection_renames_columns(self):
        rows = user_facing_compare_rows(
            [
                {
                    "Attribute": "Package",
                    "Original": "0603",
                    "Candidate": "0603",
                    "Status": "Match",
                    "Evidence": "ok",
                    "Key": "package",
                    "CompareMode": "exact",
                    "ValueRole": "identity",
                    "Required": True,
                    "Part A source": "datasheet, p. 1",
                    "Part B source": "datasheet, p. 2",
                }
            ]
        )
        self.assertEqual(rows[0]["Part A"], "0603")
        self.assertEqual(rows[0]["Part B"], "0603")
        self.assertEqual(rows[0]["Assessment"], FINDING_COMPATIBLE)
        url_only = user_facing_compare_rows(
            [
                {
                    "Attribute": "Package",
                    "Original": "0603",
                    "Candidate": "0603",
                    "Status": "Match",
                    "Evidence": "ok",
                    "Key": "package",
                    "Part A source": "Manufacturer datasheet (https://example.com/a.pdf)",
                    "Part B source": "Manufacturer datasheet (https://example.com/b.pdf)",
                }
            ]
        )
        self.assertNotEqual(url_only[0]["Assessment"], FINDING_COMPATIBLE)
        missing_provenance = user_facing_compare_rows(
            [
                {
                    "Attribute": "Package",
                    "Original": "0603",
                    "Candidate": "0603",
                    "Status": "Match",
                    "Evidence": "ok",
                    "Key": "package",
                }
            ]
        )
        self.assertEqual(missing_provenance[0]["Assessment"], FINDING_NEEDS_DATA)

    def test_user_facing_evidence_uses_plain_language_and_keeps_citations(self):
        raw = (
            "Part A DigiKey authorized API does not state this field. "
            "Part A value is from the supplier catalog. "
            "No DigiKey authorized API citation. "
            "Part B datasheet p. 3. Source URL: https://example.com/part.pdf "
            "Source field label: Mounting style. "
            "Extraction method: native PDF text. OCR is not supported."
        )
        visible_row = user_facing_compare_rows(
            [{"Attribute": "Mounting", "Evidence": raw}]
        )[0]
        visible = visible_row["Evidence"]

        for internal_term in (
            "api",
            "supplier catalog",
            "source url",
            "https://",
            "extraction method",
            "native pdf",
        ):
            self.assertNotIn(internal_term, visible.casefold())
        self.assertIn("DigiKey listing", visible)
        self.assertIn("p. 3", visible)
        self.assertIn("Source label: Mounting style", visible)
        self.assertNotIn("Key", visible_row)

    
    def test_parts_comparison_exposes_extraction_coverage_for_each_part(self):
        document = {
            "available": True,
            "source_type": "manufacturer_pdf",
            "pages": [{"page": 1, "text": "KEMET C0603C104K5RACTU"}],
            "text_page_count": 2,
            "document_page_count": 200,
            "pages_examined": 150,
            "page_cap_applied": True,
            "text_truncated": True,
            "image_only_page_count": 148,
            "search_complete": False,
            "extraction_method": "native_pdf_text",
            "ocr_supported": False,
        }
        comparison = build_parts_comparison(
            _cap(mpn="C0603C104K5RACTU"),
            _cap(mpn="C0603C104K5RACUU"),
            part_a_mpn="C0603C104K5RACTU",
            part_b_mpn="C0603C104K5RACUU",
            datasheet_a=document,
        )

        coverage = comparison["datasheet_extraction_coverage"]
        self.assertEqual(coverage["part_a"]["text_page_count"], 2)
        self.assertEqual(coverage["part_a"]["document_page_count"], 200)
        self.assertEqual(coverage["part_a"]["pages_examined"], 150)
        self.assertTrue(coverage["part_a"]["page_cap_applied"])
        self.assertFalse(coverage["part_a"]["search_complete"])
        self.assertIn("Only the first 150 pages were examined", coverage["part_a"]["summary"])
        self.assertIn(
            "No datasheet document was retrieved",
            coverage["part_b"]["summary"],
        )


class ComparePartsFamilyCoverageTests(unittest.TestCase):
    def test_asic_and_pal_use_family_specific_comparison_without_drop_in_claims(self):
        from src.component_family_profiles import get_family_profile, infer_family_id

        pal = {
            "manufacturer_part_number": "PAL16V8",
            "manufacturer": "Microchip Technology",
            "description": "Programmable array logic PAL device",
        }
        self.assertEqual(infer_family_id(pal), "FPGA / CPLD")
        pal_fields = {
            field.key for field in __import__(
                "src.component_family_profiles",
                fromlist=["comparison_fields"],
            ).comparison_fields(get_family_profile("FPGA / CPLD"))
        }
        self.assertIn("logic_resources", pal_fields)

        asic_a = {
            "manufacturer_part_number": "ASIC-001",
            "manufacturer": "Example Foundry",
            "description": "Application-specific integrated circuit",
        }
        asic_b = {
            "manufacturer_part_number": "ASIC-002",
            "manufacturer": "Example Foundry",
            "description": "Custom ASIC",
        }
        comparison = build_parts_comparison(asic_a, asic_b)
        self.assertEqual(comparison["family"], "ASIC / custom IC")
        self.assertEqual(comparison["finding"], FINDING_NEEDS_DATA)
        self.assertTrue(get_family_profile("ASIC / custom IC").requires_pinout_for_dropin)
        self.assertNotEqual(infer_family_id({"description": "Basic analog controller"}), "ASIC / custom IC")

if __name__ == "__main__":
    unittest.main()
