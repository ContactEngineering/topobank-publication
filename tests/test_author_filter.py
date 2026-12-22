"""
Tests for filtering the dataset list by author.

The filter lives in `topobank_rest_api.manager.filters`, but the author list of a
published dataset only exists where the publication app is installed, which is here.
"""

import pytest
from rest_framework.reverse import reverse
from topobank.testing.factories import (SurfaceFactory, Topography1DFactory,
                                        UserFactory)

from topobank_publication.models import Publication

AUTHORS = [
    {
        "first_name": "Hermione",
        "last_name": "Granger",
        "orcid_id": "",
        "affiliations": [{"name": "Hogwarts", "ror_id": ""}],
    },
    {
        "first_name": "Ron",
        "last_name": "Weasley",
        "orcid_id": "",
        "affiliations": [{"name": "Hogwarts", "ror_id": ""}],
    },
]


@pytest.fixture(params=["manager:surface-api-list", "manager:surface-v2-list"])
def listed(request, api_client):
    """The ids of the listed datasets, in both versions of the API."""

    def get(*authors):
        response = api_client.get(reverse(request.param), {"author": authors})
        assert response.status_code == 200
        return {surface["id"] for surface in response.data["results"]}

    return get


@pytest.fixture
def surface(db, api_client):
    """A dataset whose creator is not among the authors of its publication."""
    surface = SurfaceFactory(created_by=UserFactory(name="Albus Dumbledore"))
    Topography1DFactory(surface=surface)
    api_client.force_login(surface.created_by)
    return surface


@pytest.fixture
def published(surface):
    return Publication.publish(
        surface, "cc0-1.0", surface.created_by, AUTHORS
    ).surface


@pytest.mark.parametrize(
    "author", ["Hermione", "granger", "Hermione Granger", "ron weas"]
)
def test_authors_of_a_publication_are_found(surface, published, listed, author):
    # The draft has no author list, so only the published version matches
    assert listed(author) == {published.id}


def test_the_creator_is_still_found(surface, published, listed):
    assert listed("dumbledore") == {surface.id, published.id}


def test_several_authors_must_all_match(surface, published, listed):
    assert listed("Granger", "Weasley") == {published.id}
    assert listed("Granger", "Dumbledore") == {published.id}
    assert listed("Granger", "Malfoy") == set()


@pytest.mark.parametrize("author", ["Hogwarts", "first_name", "Granger Ron", "%"])
def test_only_names_are_searched(surface, published, listed, author):
    assert listed(author) == set()
