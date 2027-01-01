"""The list of publications is open to everyone and serializes each publication
with its citations, so its cost must not depend on how many there are."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from topobank.testing.factories import SurfaceFactory, Topography1DFactory
from topobank.testing.utils import without_mock_permission_lookups
from topobank_rest_api.supplib.pagination import TopobankPaginator

from topobank_publication.models import Publication, PublicationCollection


def _publish(nb_datasets, authors):
    publications = []
    for i in range(nb_datasets):
        surface = SurfaceFactory(name=f"Dataset {i}")
        surface.tags = ["material/steel", "polished"]
        surface.save()
        Topography1DFactory(surface=surface)
        publications.append(
            Publication.publish(surface, "cc0-1.0", surface.created_by, authors)
        )
    return publications


@pytest.mark.django_db
def test_publication_list_query_count(
    api_client, example_authors, handle_usage_statistics
):
    """Listing publications costs the same number of queries, however many
    there are, apart from the lookups of the test permission backend."""
    url = reverse("publication:publication-api-list")
    _publish(1, example_authors)

    api_client.get(url)  # warm-up: the anonymous user, caches
    with CaptureQueriesContext(connection) as baseline:
        response = api_client.get(url)
    assert response.status_code == 200, response.content

    _publish(4, example_authors)
    with CaptureQueriesContext(connection) as more:
        response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert len(response.data["results"]) == 5
    baseline_queries = without_mock_permission_lookups(baseline)
    more_queries = without_mock_permission_lookups(more)
    assert len(more_queries) == len(baseline_queries), "\n".join(more_queries)


@pytest.mark.django_db
def test_publication_list_citations_name_the_tags(
    api_client, example_authors, handle_usage_statistics
):
    (publication,) = _publish(1, example_authors)
    response = api_client.get(reverse("publication:publication-api-list"))
    (data,) = response.data["results"]
    assert data["id"] == publication.id
    keywords = "surface,topography,material/steel,polished"
    assert f"keywords = {{{keywords}}}" in data["citation"]["bibtex"]
    assert f"keywords = {{{keywords}}}" in data["citation"]["biblatex"]
    for keyword in keywords.split(","):
        assert f"KW  - {keyword}\n" in data["citation"]["ris"]


@pytest.mark.django_db
def test_publication_list_is_paginated(
    api_client, example_authors, handle_usage_statistics, monkeypatch
):
    """The list is bounded even when the request does not ask for a page."""
    _publish(3, example_authors)
    url = reverse("publication:publication-api-list")

    response = api_client.get(url)
    assert response.status_code == 200, response.content
    assert response.data["count"] == 3
    assert len(response.data["results"]) == 3

    monkeypatch.setattr(TopobankPaginator, "max_limit", 2)
    monkeypatch.setattr(TopobankPaginator, "default_limit", 1)
    assert len(api_client.get(f"{url}?limit=100000").data["results"]) == 2
    response = api_client.get(url)
    assert len(response.data["results"]) == 1
    assert response.data["next"] is not None


def _walk(api_client, url):
    """The ids of every entry of a paginated list, page by page."""
    ids = []
    while url is not None:
        data = api_client.get(url).data
        ids += [entry["id"] for entry in data["results"]]
        url = data["next"]
    return ids


@pytest.mark.django_db
def test_publication_pages_list_each_publication_once(
    api_client, example_authors, handle_usage_statistics
):
    """The pages follow a unique order, newest first, so following `next`
    neither skips nor repeats a publication."""
    publications = _publish(5, example_authors)
    url = reverse("publication:publication-api-list")

    ids = _walk(api_client, f"{url}?limit=2")

    assert ids == [p.id for p in reversed(publications)]


@pytest.mark.django_db
def test_collection_pages_list_each_collection_once(
    api_client, example_authors, handle_usage_statistics
):
    """The list of collections is paginated in a unique order too."""
    publications = _publish(1, example_authors)
    collections = []
    for i in range(5):
        collection = PublicationCollection.objects.create(
            title=f"Collection {i}",
            publisher=publications[0].publisher,
            unique_hash=f"hash-{i}",
        )
        collection.publications.set(publications)
        collections.append(collection)
    url = reverse("publication:publication-collection-api-list")

    ids = _walk(api_client, f"{url}?limit=2")

    assert ids == [c.id for c in reversed(collections)]
