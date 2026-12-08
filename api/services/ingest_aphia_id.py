"""Service function to ingest an AphiaID and its related data from WoRMS into the local cache DB."""

import logging

from django.db import transaction
from django.utils.dateparse import parse_datetime

from api.models import Taxon, Vernacular
from api.models.rank import Rank

from .rebuild_name_index import rebuild_name_index
from .worms_client import WoRMSClient, WoRMSError

logger = logging.getLogger(__name__)


class TaxonNotFound(ValueError):
    """The requested taxon is absent upstream."""


class IngestAphiaId:
    """Class to handle the ingestion of one or more AphiaIDs from WoRMS into the local cache DB."""

    def __init__(self, aphia_ids: set[int]):
        """Initialize the IngestAphiaId instance.

        Args:
            aphia_ids: A set of AphiaIDs to ingest
        """
        self.aphia_ids = aphia_ids
        self.client = WoRMSClient()
        self.leafs_dict = {}
        self._record_cache = {}
        self._classification_cache = {}
        self._vernacular_cache = {}
        self._synonym_cache = {}
        self._taxon_cache = {}
        self._processed_vernaculars = set()
        self._processed_taxa = set()

    def ingest(self, add_ranks: bool = True):
        """Ingest all AphiaIDs in the set, along with their related data, into the local cache DB.

        Args:
            add_ranks: Whether to also ingest rank information for each taxon (not implemented yet)
        """
        if add_ranks:
            self.ingest_ranks()
        failed_ids = []
        for aphia_id in sorted(self.aphia_ids):
            try:
                self.ingest_aphia_id(aphia_id)
            except Exception as e:
                logger.error("Error ingesting AphiaID=%d: %s", aphia_id, str(e))
                failed_ids.append(aphia_id)
        return failed_ids

    def ingest_ranks(self):
        """Ingest rank information for all AphiaIDs in the set, skipping duplicates from the client."""
        ranks = self.client.ranks()
        if not ranks:
            raise ValueError("No rank information found")

        self._persist_ranks(ranks)

    @transaction.atomic
    def _persist_ranks(self, ranks):
        """Write fetched ranks in a short transaction."""
        logger.info("Fetched rank information")

        seen: set[tuple[int, str]] = set()

        for rank in ranks:
            taxon_rank_id = int(rank["taxonRankID"])

            name = (rank.get("taxonRank") or "").strip()

            key = (taxon_rank_id, name)

            if key in seen:
                continue
            seen.add(key)

            self._upsert_rank(rank)
            logger.info("Ingested rank information for taxonRankID=%d", taxon_rank_id)

        logger.info(
            "Completed ingestion of rank information: %d unique ranks ingested",
            len(seen),
        )

    def ingest_aphia_id(self, aphia_id: int) -> list[Taxon]:
        """Fetch upstream data, then atomically persist taxa and their search index."""
        self.leafs_dict = {}
        self._taxon_cache = {}
        self._processed_taxa = set()
        self._processed_vernaculars = set()
        record = self._record(aphia_id)
        if not record:
            raise TaxonNotFound(f"No AphiaRecord for AphiaID={aphia_id}")
        accepted_id = int(record.get("valid_AphiaID") or aphia_id)
        accepted_record = self._record(accepted_id)
        if not accepted_record:
            raise WoRMSError("WoRMS returned an unresolved accepted taxon.")
        records = [record, accepted_record]
        classification = self._classification(accepted_id)
        if classification:
            for node_id, _, _ in self._walk_classification_tree(classification):
                node = self._record(node_id)
                if not node:
                    raise WoRMSError("WoRMS returned an incomplete classification.")
                records.append(node)
        self._vernaculars(accepted_id)
        records.extend(self._synonyms(accepted_id))
        valid_records = {}
        for item in records:
            valid_id = item.get("valid_AphiaID")
            if valid_id and int(valid_id) != int(item["AphiaID"]):
                valid_record = self._record(int(valid_id))
                if not valid_record:
                    raise WoRMSError("WoRMS returned an unresolved accepted taxon.")
                valid_records[int(valid_id)] = valid_record
        try:
            return self._persist_aphia_id(aphia_id, valid_records)
        finally:
            # Never retain model objects or processed flags after a rollback.
            self._taxon_cache = {}
            self._processed_taxa = set()
            self._processed_vernaculars = set()

    @transaction.atomic
    def _persist_aphia_id(self, aphia_id: int, valid_records: dict) -> list[Taxon]:
        """Ingest an AphiaID and its related data from WoRMS into the local cache DB.

        Args:
            aphia_id: The AphiaID to ingest
            valid_records: Previously fetched authoritative accepted-taxon records.

        Returns:
            A list of Taxon instances corresponding to the ingested AphiaID and its related data, after
        creating/updating the record, classification chain, vernacular names, and synonyms in the local cache DB.
        """
        logger.info("Starting ingestion for AphiaID=%d", aphia_id)
        self.leafs_dict = {}
        record = self._record(aphia_id)
        if not record:
            raise TaxonNotFound(f"No AphiaRecord for AphiaID={aphia_id}")
        logger.info("Fetched record for AphiaID=%d", aphia_id)
        leaf = self._upsert_taxon_from_record(record)
        self._add_leaf(leaf)
        leaf, aphia_id = self._check_accepted_id(aphia_id, record)
        if leaf:
            self._add_leaf(leaf)

        self._handle_classification_info(aphia_id)
        self._handle_vernaculars_and_synonyms(aphia_id)

        for record in valid_records.values():
            self._add_leaf(self._upsert_taxon_from_record(record))
        rebuild_name_index(aphia_ids=list(self._taxon_cache))
        logger.info("Completed ingestion for AphiaID=%d", aphia_id)
        return list(self.leafs_dict.values())

    def _add_leaf(self, taxon: Taxon) -> list[Taxon]:
        """Add a Taxon instance to the leafs_dict and return the list of unique Taxon instances.

        Args:
            taxon: The Taxon instance to add to the leafs_dict

        Returns:
            A list of unique Taxon instances corresponding to the values in the leafs_dict after adding the given taxon
        """
        self.leafs_dict[taxon.aphia_id] = taxon

    def _upsert_taxon_from_record(self, record: dict) -> Taxon:
        """Create or update a Taxon instance based on an AphiaRecord dictionary.

        Args:
            record: A dictionary representing the AphiaRecord, typically obtained from the WoRMS API

        Returns:
            The created or updated Taxon instance corresponding to the AphiaRecord
        """
        aphia_id = int(record["AphiaID"])
        if aphia_id in self._taxon_cache:
            return self._taxon_cache[aphia_id]
        valid_id = record.get("valid_AphiaID")
        status = record.get("status") or ""
        valid_taxon = None
        if valid_id and int(valid_id) != aphia_id:
            valid_taxon, _ = Taxon.objects.get_or_create(
                aphia_id=int(valid_id),
                defaults={
                    "scientific_name": record.get("valid_name") or "",
                    "rank": record.get("rank") or "",
                    "status": "accepted",
                },
            )

        worms_modified = record.get("modified")
        worms_modified_dt = parse_datetime(worms_modified) if worms_modified else None

        taxon, _ = Taxon.objects.update_or_create(
            aphia_id=aphia_id,
            defaults={
                "scientific_name": record.get("scientificname") or "",
                "rank": record.get("rank") or "",
                "status": status,
                "valid_taxon": valid_taxon,
                "worms_modified": worms_modified_dt,
                "source_url": record.get("url"),
            },
        )
        self._taxon_cache[aphia_id] = taxon
        return taxon

    def _upsert_rank(self, rank_record: dict):
        """Create or update a Rank instance based on a rank record dictionary.

        Args:
            rank_record: A dictionary representing the rank information, typically obtained from the WoRMS API
        """
        name = rank_record.get("taxonRank")
        rank_id = rank_record.get("taxonRankID")
        Rank.objects.update_or_create(
            rank_id=int(rank_id),
            name=name.strip() if name else "",
        )

    def _walk_classification_tree(self, tree: dict) -> list[tuple[int, str, str]]:
        """Returns a root->leaf chain for the /AphiaClassificationByAphiaID/{id} nested structure.

        Args:
            tree: A nested dictionary representing the classification chain, typically obtained from the WoRMS API

        Returns:
            A list of tuples containing the AphiaID, rank, and scientific name for each taxon in classification chain.
        """
        chain = []
        current = tree
        seen = set()
        while current is not None:
            node_id = int(current["AphiaID"])
            if node_id in seen:
                raise WoRMSError("WoRMS returned a cyclic classification.")
            seen.add(node_id)
            chain.append((int(current["AphiaID"]), current.get("rank") or "", current.get("scientificname") or ""))
            current = current.get("child")
        return chain

    def _check_accepted_id(self, aphia_id: int, record: dict) -> tuple[Taxon | None, int]:
        """Check if the given AphiaID is unaccepted and return the valid taxon and its AphiaID if so.

        Args:
            aphia_id: The original AphiaID to check
            record: The AphiaRecord dictionary corresponding to the original AphiaID

        Returns:
            A tuple containing the Taxon instance corresponding to the valid taxon (or original taxon if accepted) and
        the AphiaID of the valid taxon (or original AphiaID if accepted)
        """
        leaf = None
        if record.get("valid_AphiaID") and int(record["valid_AphiaID"]) != aphia_id:
            logger.info(
                "AphiaID=%d is unaccepted, also ingesting valid taxon AphiaID=%s", aphia_id, record.get("valid_AphiaID")
            )
            valid_id = record.get("valid_AphiaID")
            if valid_id:
                valid_record = self._record(int(valid_id))
                if valid_record:
                    leaf = self._upsert_taxon_from_record(valid_record)
                aphia_id = int(valid_id)
        return leaf, aphia_id

    def _handle_classification_info(self, aphia_id: int):
        """Fetch and process the classification chain for the given AphiaID, creating/updating Taxon records as needed.

        Args:
            aphia_id: The AphiaID for which to fetch the classification chain

        Returns:
            The updated list of Taxon instances including any new records created/updated for the classification chain
        """
        classification = self._classification(aphia_id)
        if classification:
            chain = self._walk_classification_tree(classification)
            prev_taxon = None
            for node_id, _, _ in chain:
                if node_id in self._processed_taxa:
                    prev_taxon = self._taxon_cache[node_id]
                    self._add_leaf(prev_taxon)
                    continue
                logger.info("Processing classification node AphiaID=%d for root AphiaID=%d", node_id, aphia_id)
                record = self._record(node_id)
                leaf = self._upsert_taxon_from_record(record)
                self._processed_taxa.add(node_id)
                self._add_leaf(leaf)
                if prev_taxon is not None and leaf.parent_id != prev_taxon.aphia_id:
                    leaf.parent = prev_taxon
                    leaf.save(update_fields=["parent"])
                prev_taxon = leaf

        logger.info("Processed classification for AphiaID=%d, now processing vernaculars and synonyms", aphia_id)

    def _handle_vernaculars_and_synonyms(self, aphia_id: int):
        """Fetch and process the vernacular and synonyms for the given AphiaID, creating/updating records as needed.

        Args:
            aphia_id: The AphiaID for which to fetch vernacular names and synonyms
        """
        if aphia_id in self._processed_vernaculars:
            return

        # Classification ancestors belong in the tree, but the names returned
        # by WoRMS belong only to the requested accepted taxon.
        leaf = Taxon.objects.get(aphia_id=aphia_id)
        vernaculars = self._vernaculars(aphia_id)
        Vernacular.objects.filter(taxon=leaf).delete()
        logger.info("Processing vernaculars and synonyms for AphiaID=%d", aphia_id)
        to_create = []
        seen_vernaculars: set[tuple[str, str]] = set()
        for vernacular in vernaculars:
            name = (vernacular.get("vernacular") or "").strip()
            lang = (vernacular.get("language_code") or "").strip()
            if name and lang:
                key = (name, lang)
                if key in seen_vernaculars:
                    continue
                seen_vernaculars.add(key)
                to_create.append(Vernacular(taxon=leaf, name=name, language_code=lang))
        if to_create:
            Vernacular.objects.bulk_create(to_create)

        for synonym_record in self._synonyms(aphia_id):
            self._add_leaf(self._upsert_taxon_from_record(synonym_record))
        self._processed_vernaculars.add(aphia_id)

    def _record(self, aphia_id: int) -> dict | None:
        """Fetch the AphiaRecord for a given AphiaID, using a cache to avoid redundant API calls.

        Args:
            aphia_id: The AphiaID for which to fetch the record.

        Returns:
            A dictionary representing the AphiaRecord, or None if not found.
        """
        if aphia_id not in self._record_cache:
            self._record_cache[aphia_id] = self.client.record(aphia_id)
        return self._record_cache[aphia_id]

    def _classification(self, aphia_id: int) -> dict | None:
        """Fetch the classification for a given AphiaID, using a cache to avoid redundant API calls.

        Args:
            aphia_id: The AphiaID for which to fetch the classification.

        Returns:
            A dictionary representing the classification, or None if not found.
        """
        if aphia_id not in self._classification_cache:
            self._classification_cache[aphia_id] = self.client.classification(aphia_id)
        return self._classification_cache[aphia_id]

    def _vernaculars(self, aphia_id: int) -> list[dict]:
        """Fetch the vernacular names for a given AphiaID, using a cache to avoid redundant API calls.

        Args:
            aphia_id: The AphiaID for which to fetch the vernacular names.

        Returns:
            A list of dictionaries representing the vernacular names, or an empty list if not found.
        """
        if aphia_id not in self._vernacular_cache:
            self._vernacular_cache[aphia_id] = self.client.vernaculars(aphia_id) or []
        return self._vernacular_cache[aphia_id]

    def _synonyms(self, aphia_id: int) -> list[dict]:
        """Fetch the synonyms for a given AphiaID, using a cache to avoid redundant API calls.

        Args:
            aphia_id: The AphiaID for which to fetch the synonyms.

        Returns:
            A list of dictionaries representing the synonyms, or an empty list if not found.
        """
        if aphia_id not in self._synonym_cache:
            self._synonym_cache[aphia_id] = self.client.synonyms(aphia_id) or []
        return self._synonym_cache[aphia_id]
