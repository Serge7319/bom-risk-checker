from unittest.mock import patch

from integrations import newark_client


class Response:
    def __init__(self, products):
        self.products = products

    def raise_for_status(self):
        pass

    def json(self):
        return {"manufacturerPartNumberSearchReturn": {"products": self.products}}


def test_explicit_base_identity_is_required_for_packaging_variant():
    products = [
        {"manufacturerPartNumber": "ABC-TR", "baseManufacturerPartNumber": "ABC", "brandName": "Maker"}
    ]
    with patch.object(newark_client, "get_secret", return_value="test"), \
         patch.object(newark_client.requests, "get", return_value=Response(products)):
        result = newark_client.search_newark_by_part_number("ABC")
    assert result["manufacturer_part_number"] == "ABC"
    assert result["supplier_packaging_mpn"] == "ABC-TR"
    assert result["packaging_identity_basis"] == "provider_explicit_base_mpn"


def test_suffix_and_electrical_variants_do_not_match_without_base_evidence():
    for candidate in ("ABC-TR", "ABC-CT", "ABCRL", "ABC/MS", "ABC-PDBVR"):
        with patch.object(newark_client, "get_secret", return_value="test"), \
             patch.object(newark_client.requests, "get", return_value=Response([
                 {"manufacturerPartNumber": candidate, "brandName": "Maker"}
             ])):
            result = newark_client.search_newark_by_part_number("ABC")
        assert not result.get("manufacturer_part_number")
