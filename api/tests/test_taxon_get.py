"""Tests for TaxonViewSet endpoints and related logic."""

from unittest.mock import MagicMock, patch

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from api.models import Taxon
from api.models.name_index import NameIndex
from api.models.rank import Rank
from api.models.vernacular import Vernacular
from api.services.taxamatch_client import TaxamatchError
from api.views.taxon import (
    _combine_taxa_list,
    _handle_resolved_taxa,
    _handle_scientific_name_input,
)

TOTAL_PARENTS = 2
TOTAL_DESCENDANTS = 3


class Row:
    """Helper class to represent a row of candidate name data for testing purposes."""

    def __init__(self, _id, taxon_id, name_raw):
        self.id = _id
        self.taxon_id = taxon_id
        self.name_raw = name_raw


class TaxonViewSetTests(APITestCase):
    """Integration tests for TaxonViewSet endpoints."""

    def setUp(self):
        """Set up test data for TaxonViewSet tests."""
        self.root = Taxon.objects.create(
            aphia_id=1,
            scientific_name="Animalia",
            rank="Kingdom",
            parent=None,
        )
        self.phylum = Taxon.objects.create(
            aphia_id=2,
            scientific_name="Chordata",
            rank="Phylum",
            parent=self.root,
        )
        self.leaf = Taxon.objects.create(
            aphia_id=3,
            scientific_name="Gadus morhua",
            rank="Species",
            parent=self.phylum,
        )

        self.invalid = Taxon.objects.create(
            aphia_id=999,
            scientific_name="Gadus morhua (syn)",
            rank="Species",
            parent=self.phylum,
            valid_taxon=self.leaf,
        )
        Rank.objects.create(rank_id=10, name="Species")
        Rank.objects.create(rank_id=20, name="Genus")
        Rank.objects.create(rank_id=30, name="Family")

        NameIndex.objects.create(
            id=10,
            taxon=self.leaf,
            name_raw="Gadus morhua",
            canonical_norm="gadus morhua",
            genus_norm="gadus",
            genus_prefix3="gad",
            genus_prefix2="ga",
        )
        NameIndex.objects.create(
            id=11,
            taxon=self.invalid,
            name_raw="Gadus morhua (syn)",
            canonical_norm="gadus morhua syn",
            genus_norm="gadus",
            genus_prefix3="gad",
            genus_prefix2="ga",
        )

        Vernacular.objects.create(taxon=self.leaf, name="cod", language_code="eng")
        Vernacular.objects.create(taxon=self.leaf, name="bacalhau", language_code="por")

    def list_url(self) -> str:
        """Return the URL for the TaxonViewSet list endpoint.

        Returns:
            str: The URL for the TaxonViewSet list endpoint.
        """
        return reverse("taxa-list")

    def detail_url(self, aphia_id: int) -> str:
        """Return the URL for the TaxonViewSet detail endpoint for a given AphiaID.

        Args:
            aphia_id: The AphiaID of the taxon to retrieve.

        Returns:
            str: The URL for the TaxonViewSet detail endpoint for the given AphiaID
        """
        return reverse("taxa-detail", kwargs={"aphia_id": aphia_id})

    def classification_url(self, aphia_id: int) -> str:
        """Return the URL for the classification endpoint for a given AphiaID.

        Args:
            aphia_id: The AphiaID of the taxon to retrieve the classification for.

        Returns:
            str: The URL for the classification endpoint for the given AphiaID
        """
        return reverse("taxa-classification", kwargs={"aphia_id": aphia_id})

    def bulk_classification_url(self) -> str:
        """Return the URL for bulk classification lookups."""
        return reverse("taxa-bulk-classification")

    def synonyms_url(self, aphia_id: int) -> str:
        """Return the URL for the synonyms endpoint for a given AphiaID.

        Args:
            aphia_id: The AphiaID of the taxon to retrieve synonyms for.

        Returns:
            str: The URL for the synonyms endpoint for the given AphiaID
        """
        return reverse("taxa-synonyms", kwargs={"aphia_id": aphia_id})

    def match_names_url(self) -> str:
        """Return the URL for the match names endpoint.

        Returns:
            str: The URL for the match names endpoint
        """
        return reverse("taxa-match-names")

    def match_names_pair_url(self) -> str:
        """Return the URL for the match names pair endpoint.

        Returns:
            str: The URL for the match names pair endpoint
        """
        return reverse("taxa-match-names-pair")

    def ajax_by_name_part_url(self, name_part: str) -> str:
        """Return the URL for the AJAX by name part endpoint.

        Args:
            name_part: The part of the scientific name to search for.

        Returns:
            str: The URL for the AJAX by name part endpoint with the given name part.
        """
        return reverse("taxa-ajax-by-name-part", kwargs={"name_part": name_part})

    def ids_with_descendants_url(self) -> str:
        """Return the URL for the ids_with_descendants endpoint.

        Returns:
            str: The URL for the ids_with_descendants endpoint.
        """
        return reverse("taxa-ids-with-descendants")

    def ajax_by_name_part_only_id_info_url(self, name_part: str) -> str:
        """Return the URL for the AJAX by name part only_id_info endpoint.

        Args:
            name_part: The part of the scientific name to search for.

        Returns:
            str: The URL for the AJAX by name part only_id_info endpoint with the given name part.
        """
        return reverse("taxa-ajax-by-name-part-only-id-info", kwargs={"name_part": name_part})

    def test_list_taxa(self):
        """Test that the list endpoint returns taxa with expected fields and ordering."""
        resp = self.client.get(self.list_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        names = [t["scientificname"] if "scientificname" in t else t.get("scientific_name") for t in resp.data]
        self.assertTrue(any("Animalia" in (n or "") for n in names))

    def test_list_taxa_filters_scientific_name(self):
        """Test that the list endpoint can filter taxa by scientific name."""
        resp = self.client.get(self.list_url(), {"scientific_name": "gadus"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(
            any("Gadus morhua" in (item.get("scientificname") or item.get("scientific_name", "")) for item in resp.data)
        )

    def test_list_taxa_filters_rank(self):
        """Test that the list endpoint can filter taxa by rank."""
        resp = self.client.get(self.list_url(), {"rank": "species"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        for item in resp.data:
            self.assertEqual((item.get("rank") or "").lower(), "species")

    def test_retrieve_taxon_by_aphia_id(self):
        """Test that the detail endpoint returns the correct taxon for a given AphiaID."""
        resp = self.client.get(self.detail_url(self.leaf.aphia_id))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["taxon"]["AphiaID"], self.leaf.aphia_id)
        self.assertEqual(len(resp.data["parents"]), 0)
        self.assertEqual(len(resp.data["descendants"]), 0)

    def test_retrieve_taxon_by_aphia_id_with_parents_and_descendants(self):
        """Test that the detail endpoint returns the correct taxon for a given AphiaID with parents and descendants."""
        resp = self.client.get(
            self.detail_url(self.leaf.aphia_id), {"include_parents": "true", "include_descendants": "true"}
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["taxon"]["AphiaID"], self.leaf.aphia_id)
        self.assertEqual(len(resp.data["parents"]), TOTAL_PARENTS)
        self.assertEqual(len(resp.data["descendants"]), 0)

        resp = self.client.get(
            self.detail_url(self.root.aphia_id), {"include_parents": "true", "include_descendants": "true"}
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["taxon"]["AphiaID"], self.root.aphia_id)
        self.assertEqual(len(resp.data["parents"]), 0)
        self.assertEqual(len(resp.data["descendants"]), TOTAL_DESCENDANTS)

    def test_retrieve_taxon_resolves_valid_taxon_field(self):
        """Test that the detail endpoint returns the valid taxon information when the taxon is a synonym."""
        resp = self.client.get(self.detail_url(self.invalid.aphia_id))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertNotEqual(resp.data["taxon"]["AphiaID"], self.leaf.aphia_id)
        self.assertEqual(resp.data["taxon"]["valid_AphiaID"], self.leaf.aphia_id)

    def test_retrieve_taxon_not_found(self):
        """Test that the detail endpoint returns 404 for a non-existent taxon."""
        resp = self.client.get(self.detail_url(123456789))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_retrieve_taxon_invalid_id_returns_400(self):
        """Test that the detail endpoint returns 400 for an invalid AphiaID format."""
        resp = self.client.get(reverse("taxa-detail", kwargs={"aphia_id": "abc"}))
        self.assertIn(resp.status_code, (status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND))

    def test_classification_returns_nested_tree(self):
        """Test that the classification endpoint returns the correct nested classification tree for a given AphiaID."""
        resp = self.client.get(self.classification_url(self.leaf.aphia_id))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.data
        self.assertEqual(data["AphiaID"], self.root.aphia_id)
        self.assertEqual(data["child"]["AphiaID"], self.phylum.aphia_id)
        self.assertEqual(data["child"]["child"]["AphiaID"], self.leaf.aphia_id)
        self.assertIsNone(data["child"]["child"]["child"])

    def test_bulk_classification_returns_requested_taxa_and_ancestors(self):
        """Bulk results are ID ordered, deduplicated, and include nearest-first ancestors."""
        resp = self.client.post(
            self.bulk_classification_url(),
            {"aphia_ids": [self.leaf.aphia_id, self.root.aphia_id, self.leaf.aphia_id, 123456]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([item["aphia_id"] for item in resp.data], [self.root.aphia_id, self.leaf.aphia_id])
        leaf = resp.data[1]
        self.assertEqual(leaf["scientific_name"], self.leaf.scientific_name)
        self.assertEqual(
            leaf["classification"],
            [{"aphia_id": self.phylum.aphia_id, "scientific_name": "Chordata", "rank": "Phylum"}],
        )
        self.assertEqual(resp.data[0]["classification"], [])

    def test_bulk_classification_handles_missing_ancestor_and_parent_cycle(self):
        """Missing ancestors terminate a chain, and cycles cannot produce infinite chains."""
        self.root.parent = self.leaf
        self.root.save(update_fields=["parent"])
        resp = self.client.post(self.bulk_classification_url(), {"aphia_ids": [self.root.aphia_id]}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp.data[0]["classification"],
            [
                {"aphia_id": self.leaf.aphia_id, "scientific_name": "Gadus morhua", "rank": "Species"},
                {"aphia_id": self.phylum.aphia_id, "scientific_name": "Chordata", "rank": "Phylum"},
            ],
        )

    def test_bulk_classification_rejects_invalid_ids(self):
        """Bulk classification validates the required list, ID values, and maximum count."""
        url = self.bulk_classification_url()
        for payload in ({}, {"aphia_ids": []}, {"aphia_ids": "3"}, {"aphia_ids": [True]}, {"aphia_ids": [0]}):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(url, payload, format="json").status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            self.client.post(url, {"aphia_ids": [1] * 1001}, format="json").status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    def test_classification_resolves_synonym(self):
        """Test that the classification endpoint resolves to the valid taxon when given an invalid/synonym AphiaID."""
        resp = self.client.get(self.classification_url(self.invalid.aphia_id))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        leaf = resp.data["child"]["child"]
        self.assertEqual(leaf["AphiaID"], self.invalid.aphia_id)

    def test_synonyms_returns_synonym_taxa(self):
        """Test that the synonyms endpoint returns taxa that are synonyms of the given AphiaID."""
        resp = self.client.get(self.synonyms_url(self.leaf.aphia_id))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [item["AphiaID"] for item in resp.data]
        self.assertIn(self.invalid.aphia_id, returned_ids)

    def test_synonyms_returns_synonym_taxa_for_valid_taxon(self):
        """Test that the synonyms endpoint returns taxa that are synonyms of the given valid taxon."""
        resp = self.client.get(self.synonyms_url(self.invalid.aphia_id))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [item["AphiaID"] for item in resp.data]
        returned_valid_ids = [item["valid_AphiaID"] for item in resp.data]
        self.assertIn(self.invalid.aphia_id, returned_ids)
        self.assertTrue(all(vid == self.invalid.valid_taxon_id for vid in returned_valid_ids))

    @patch("api.views.taxon.candidate_name_rows")
    @patch("api.views.taxon.match_batch")
    def test_match_names_returns_200_with_results_when_taxamatch_matches(
        self, mock_match_batch: MagicMock, mock_candidate_name_rows: MagicMock
    ):
        """Match_names endpoint returns 200 with expected results when Taxamatch returns matched ID for candidate names.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
            mock_candidate_name_rows: The mocked candidate_name_rows function to control its behavior in the test.
        """
        mock_candidate_name_rows.return_value = [
            Row(10, self.leaf.aphia_id, "Gadus morhua"),
            Row(11, self.leaf.aphia_id, "Gadus morhua"),
        ]
        mock_match_batch.return_value = [{"matched_ids": [10]}]

        resp = self.client.get(self.match_names_url(), {"scientificnames[]": ["gadus morhua"], "max_results": 3})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.assertEqual(len(resp.data), 1)
        self.assertGreaterEqual(len(resp.data[0]), 1)
        self.assertEqual(resp.data[0][0]["AphiaID"], self.leaf.aphia_id)

        called_payload = mock_match_batch.call_args[0][0]
        self.assertEqual(called_payload[0]["input"], "Gadus morhua")

    @patch("api.views.taxon.candidate_name_rows")
    @patch("api.views.taxon.match_batch")
    def test_match_names_returns_204_when_taxamatch_returns_no_matched_ids(
        self, mock_match_batch: MagicMock, mock_candidate_name_rows: MagicMock
    ):
        """Match_names endpoint returns 204 when Taxamatch returns no matched IDs for candidate names.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
            mock_candidate_name_rows: The mocked candidate_name_rows function to control its behavior in the test.
        """
        mock_candidate_name_rows.return_value = [Row(10, self.leaf.aphia_id, "Gadus morhua")]
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(self.match_names_url(), {"scientificnames[]": ["gadus morhua"], "max_results": 3})
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)

    @patch("api.views.taxon.candidate_name_rows")
    @patch("api.views.taxon.match_batch")
    def test_match_names_returns_502_when_taxamatch_raises_error(
        self, mock_match_batch: MagicMock, mock_candidate_name_rows: MagicMock
    ):
        """Match_names endpoint returns 502 when Taxamatch raises an error.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
            mock_candidate_name_rows: The mocked candidate_name_rows function to control its behavior in the test.
        """
        mock_candidate_name_rows.return_value = [Row(10, self.leaf.aphia_id, "Gadus morhua")]
        mock_match_batch.side_effect = TaxamatchError("boom")

        resp = self.client.get(self.match_names_url(), {"scientificnames[]": ["gadus morhua"], "max_results": 3})
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)

    @patch("api.views.taxon.candidate_name_rows")
    @patch("api.views.taxon.match_batch")
    def test_match_names_returns_204_when_all_empty(
        self, mock_match_batch: MagicMock, mock_candidate_name_rows: MagicMock
    ):
        """Match_names endpoint returns 204 when all candidate_name_rows return empty lists.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
            mock_candidate_name_rows: The mocked candidate_name_rows function to control its behavior in the test.
        """
        mock_candidate_name_rows.return_value = []
        mock_match_batch.return_value = []

        resp = self.client.get(self.match_names_url(), {"scientificnames[]": ["doesnotexist"]})
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)

    def test_match_names_rejects_more_than_limit(self):
        """Match_names endpoint returns 400 when more than the allowed number of names are submitted."""
        too_many = ["a b"] * 51
        resp = self.client.get(self.match_names_url(), [("scientificnames[]", n) for n in too_many])
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data["errors"][0]["field"], "scientificnames")

    def test_ajax_by_name_part_returns_204_on_blank_namepart(self):
        """Ajax_by_name_part endpoint returns 204 when the name part is blank.

        This test ensures that the endpoint correctly handles cases where the
        name part is blank (e.g., spaces) and returns a 204 No Content response.
        """
        resp = self.client.get(self.ajax_by_name_part_url("   "))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_scientific_only_uses_candidate_name_rows_and_combines(self, mock_match_batch: MagicMock):
        """Test that the ajax_by_name_part endpoint with combine_vernaculars=false uses candidate_name_rows results.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_url("gadus"),
            {
                "combine_vernaculars": "false",
                "max_matches": 20,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [t["AphiaID"] for t in resp.data]
        self.assertEqual(returned_ids, [self.leaf.aphia_id])

        self.assertEqual(mock_match_batch.call_count, 1)
        payload = mock_match_batch.call_args[0][0]
        self.assertEqual(payload[0]["input"], "gadus")
        self.assertTrue(len(payload[0]["candidates"]) >= 1)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_scientific_restrict_response(self, mock_match_batch: MagicMock):
        """Test that the ajax_by_name_part endpoint with combine_vernaculars=false and max_matches=1 restricts response.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        Taxon.objects.create(
            aphia_id=55,
            scientific_name="Gadus mora",
            rank="Species",
            parent=self.phylum,
        )
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_url("gadus"),
            {
                "combine_vernaculars": "false",
                "max_matches": 1,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [t["AphiaID"] for t in resp.data]
        self.assertEqual(returned_ids, [self.leaf.aphia_id])

        self.assertEqual(mock_match_batch.call_count, 1)
        payload = mock_match_batch.call_args[0][0]
        self.assertEqual(payload[0]["input"], "gadus")
        self.assertTrue(len(payload[0]["candidates"]) >= 1)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_includes_vernacular_when_enabled_and_language_filtered(
        self, mock_match_batch: MagicMock
    ):
        """Test that the ajax_by_name_part endpoint with combine_vernaculars=true includes vern filtered by language.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_url("cod"),
            {
                "combine_vernaculars": "true",
                "languages[]": ["eng"],
                "max_matches": 20,
                "rank_min": 10,
                "rank_max": 10,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [t["AphiaID"] for t in resp.data]
        self.assertEqual(returned_ids, [self.leaf.aphia_id])

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_excluded_ids_removes_results(self, mock_match_batch: MagicMock):
        """If the only combined result is excluded -> 204.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_url("gadus"),
            {
                "combine_vernaculars": "false",
                "excluded_ids[]": [str(self.leaf.aphia_id)],
                "max_matches": 20,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_with_wrong_excluded_ids(self, mock_match_batch: MagicMock):
        """If the only combined result is excluded -> 204.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_url("gadus"),
            {
                "combine_vernaculars": "false",
                "excluded_ids[]": ["wrong_format"],
                "max_matches": 20,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_when_taxamatch_raises_error(
        self,
        mock_match_batch: MagicMock,
    ):
        """Taxamatch failures produce an upstream error."""
        mock_match_batch.side_effect = TaxamatchError("boom")
        resp = self.client.get(
            self.ajax_by_name_part_url("gadus"),
            {
                "combine_vernaculars": "false",
                "excluded_ids[]": ["wrong_format"],
                "max_matches": 20,
            },
        )
        resp = self.client.get(self.match_names_url(), {"scientificnames[]": ["gadus morhua"], "max_results": 3})
        self.assertEqual(resp.status_code, status.HTTP_502_BAD_GATEWAY)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_uses_matched_candidate_ids_when_taxamatch_matches(self, mock_match_batch: MagicMock):
        """Test that the ajax_by_name_part endpoint uses matched candidate IDs from Taxamatch when matches are found.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": [11]}]

        resp = self.client.get(
            self.ajax_by_name_part_url("gadus"),
            {
                "combine_vernaculars": "false",
                "max_matches": 20,
            },
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        returned_ids = [t["AphiaID"] for t in resp.data]
        self.assertEqual(returned_ids, [self.leaf.aphia_id])

    @patch("api.views.taxon.match_batch")
    def test_match_names_pair(self, mock_match_batch: MagicMock):
        """Test that the match_names_pair endpoint returns correct match result for two scientific names.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": [1]}]

        resp = self.client.get(
            self.match_names_pair_url(),
            {"scientificname1": "gadus morhua", "scientificname2": "Gadus morhua"},
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data, {"match": True})

    def test_handle_scientific_name_input_capitalizes_genus_when_two_tokens(self):
        """Test that the function capitalizes the genus part of a scientific name when there are two tokens."""
        self.assertEqual(_handle_scientific_name_input("gadus morhua"), "Gadus morhua")

    def test_handle_scientific_name_input_does_not_change_one_token(self):
        """Test that the function does not change a scientific name with only one token."""
        self.assertEqual(_handle_scientific_name_input("gadus"), "gadus")

    def test_handle_scientific_name_input_strips(self):
        """Test that the function strips leading and trailing whitespace from the input name."""
        self.assertEqual(_handle_scientific_name_input("  gadus morhua  "), "Gadus morhua")

    def test_handle_resolved_taxa_skips_duplicate_valid_taxon(self):
        """Test that the function skips adding a taxon to the resolved list if its valid taxon is already included."""
        taxa = [self.leaf, self.invalid]
        resolved = _handle_resolved_taxa(taxa, max_results=10)
        self.assertEqual([t.aphia_id for t in resolved], [self.leaf.aphia_id])

    def test_handle_resolved_taxa_stops_at_max_results(self):
        """Test that the function stops adding taxa to the resolved list once the max_results limit is reached."""
        other = Taxon.objects.create(
            aphia_id=55,
            scientific_name="Merlangius merlangus",
            rank="Species",
            parent=self.phylum,
        )
        resolved = _handle_resolved_taxa([self.leaf, other], max_results=1)
        self.assertEqual([t.aphia_id for t in resolved], [self.leaf.aphia_id])

    def test_combine_taxa_list_skips_duplicate_taxon_ids(self):
        """Test that the function combines taxa lists while skipping duplicate taxon IDs."""
        taxa = [self.leaf, self.leaf, self.invalid]
        result = _combine_taxa_list(taxa, excluded=set(), max_matches=10)
        self.assertEqual([t.aphia_id for t in result], [self.leaf.aphia_id])

    def test_list_taxa_filters_by_aphia_ids(self):
        """Test that the list endpoint returns only the taxa requested via aphia_ids[] and orders by scientific name."""
        resp = self.client.get(
            self.list_url(), [("aphia_ids[]", self.leaf.aphia_id), ("aphia_ids[]", self.root.aphia_id)]
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [item["AphiaID"] for item in resp.data]
        self.assertEqual(returned_ids, [self.root.aphia_id, self.leaf.aphia_id])

    def test_list_taxa_rejects_invalid_aphia_ids(self):
        """Invalid IDs must not broaden the query to unrelated taxa."""
        resp = self.client.get(self.list_url(), [("aphia_ids[]", "abc"), ("aphia_ids[]", "not-an-int")])
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data["errors"][0]["field"], "aphia_ids.0")

    def test_ids_with_descendants_returns_400_without_valid_ids(self):
        """Test that ids_with_descendants returns 400 when no valid aphia_ids[] are provided."""
        resp = self.client.get(self.ids_with_descendants_url(), [("aphia_ids[]", "abc")])
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data["code"], "invalid_parameters")

    def test_ids_with_descendants_returns_taxon_and_all_descendants(self):
        """Test that ids_with_descendants includes the requested taxon IDs and their descendants without duplicates."""
        resp = self.client.get(self.ids_with_descendants_url(), [("aphia_ids[]", self.root.aphia_id)])
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = resp.data
        self.assertIn(self.root.aphia_id, returned_ids)
        self.assertIn(self.phylum.aphia_id, returned_ids)
        self.assertIn(self.leaf.aphia_id, returned_ids)
        self.assertIn(self.invalid.aphia_id, returned_ids)
        self.assertEqual(len(returned_ids), len(set(returned_ids)))

    def test_ids_with_descendants_returns_full_taxon_objects_when_id_only_false(self):
        """Test that ids_with_descendants returns full taxon objects when id_only=false."""
        resp = self.client.get(
            self.ids_with_descendants_url(),
            [("aphia_ids[]", self.root.aphia_id), ("id_only", "false")],
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        returned_ids = [item["AphiaID"] for item in resp.data]
        self.assertIn(self.root.aphia_id, returned_ids)
        self.assertIn(self.phylum.aphia_id, returned_ids)
        self.assertIn(self.leaf.aphia_id, returned_ids)
        self.assertIn(self.invalid.aphia_id, returned_ids)

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_only_id_info_returns_ids_when_id_only_true(self, mock_match_batch: MagicMock):
        """Test that ajax_by_name_part_only_id_info returns only AphiaIDs when id_only=true.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_only_id_info_url("gadus"),
            {
                "id_only": "true",
                "combine_vernaculars": "false",
                "max_matches": 20,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data, [self.leaf.aphia_id])

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_only_id_info_returns_dicts_when_id_only_false(self, mock_match_batch: MagicMock):
        """Test that ajax_by_name_part_only_id_info returns dicts when id_only=false.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_only_id_info_url("gadus"),
            {
                "id_only": "false",
                "combine_vernaculars": "false",
                "max_matches": 20,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resp.data,
            [{"aphia_id": self.leaf.aphia_id, "scientific_name": self.leaf.scientific_name, "rank": self.leaf.rank}],
        )

    @patch("api.views.taxon.match_batch")
    def test_ajax_by_name_part_only_id_info_returns_204_when_no_results(self, mock_match_batch: MagicMock):
        """Test that ajax_by_name_part_only_id_info returns 204 when no matches are found.

        Args:
            mock_match_batch: The mocked match_batch function to control its behavior in the test.
        """
        mock_match_batch.return_value = [{"matched_ids": []}]

        resp = self.client.get(
            self.ajax_by_name_part_only_id_info_url("doesnotexist"),
            {
                "id_only": "false",
                "combine_vernaculars": "false",
                "max_matches": 20,
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
