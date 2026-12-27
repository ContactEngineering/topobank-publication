"""
Tests for the groups of the dataset list and for its order by date, with
published datasets.

Both live in `topobank_rest_api.manager.filters`, but what they do with a
published dataset can only be exercised where the publication app is
installed, which is here (as for `test_version_collapsing.py`).
"""

from datetime import datetime, timezone

import pytest
from rest_framework.reverse import reverse
from topobank.manager.models import Surface
from topobank.testing.factories import SurfaceFactory, Topography1DFactory, UserFactory

from topobank_publication.models import Publication


def _publish(user, name, authors):
    """Publish a new dataset of `user`; returns the original and the published copy."""
    original = SurfaceFactory(name=name, created_by=user)
    # A dataset needs one processed measurement to be publishable
    Topography1DFactory(surface=original)
    publication = Publication.publish(original, "cc0-1.0", user, authors)
    return original, publication.surface


def _listed(api_client, **query):
    response = api_client.get(reverse("manager:surface-v2-list"), query)
    assert response.status_code == 200, response.data
    return [surface["id"] for surface in response.data["results"]]


@pytest.fixture
def datasets(example_authors):
    """Datasets of Alice and Bob, of every kind Alice can and cannot see."""
    alice, bob = UserFactory(), UserFactory()
    mine = SurfaceFactory(name="Mine", created_by=alice)
    my_original, my_published = _publish(alice, "Mine, published", example_authors)
    shared = SurfaceFactory(name="Shared", created_by=bob)
    shared.grant_permission(alice, "view")
    SurfaceFactory(name="Private", created_by=bob)
    their_original, their_published = _publish(bob, "Theirs, published", example_authors)
    return {
        "alice": alice,
        "mine": {mine.id, my_original.id, my_published.id},
        "shared": {shared.id},
        "public": {my_published.id, their_published.id},
    }


@pytest.mark.django_db
def test_mine_includes_what_i_published(api_client, datasets):
    api_client.force_login(datasets["alice"])
    listed = _listed(api_client, sharing_status="mine")
    assert set(listed) == datasets["mine"]
    assert len(listed) == len(datasets["mine"])


@pytest.mark.django_db
def test_shared_leaves_out_published_datasets(api_client, datasets):
    """Everybody can see those: they are public, not shared with me."""
    api_client.force_login(datasets["alice"])
    assert set(_listed(api_client, sharing_status="shared")) == datasets["shared"]


@pytest.mark.django_db
def test_public_is_what_is_published(api_client, datasets):
    api_client.force_login(datasets["alice"])
    assert set(_listed(api_client, sharing_status="public")) == datasets["public"]


@pytest.mark.django_db
def test_a_dataset_in_two_groups_is_listed_once(api_client, datasets):
    """What I published is mine and public."""
    api_client.force_login(datasets["alice"])
    expected = datasets["mine"] | datasets["public"]
    listed = _listed(api_client, sharing_status="mine,public")
    assert set(listed) == expected
    assert len(listed) == len(expected)

    everything = expected | datasets["shared"]
    listed = _listed(api_client, sharing_status="mine,shared,public")
    assert set(listed) == everything
    assert len(listed) == len(everything)
    # ...which is all Alice can see
    assert set(_listed(api_client)) == everything


@pytest.mark.django_db
@pytest.mark.parametrize(
    "sharing_status, sees_public",
    [("public", True), ("mine,public", True), ("mine,shared,public", True),
     ("mine", False), ("mine,shared", False)],
)
def test_a_visitor_sees_the_public_part_of_a_union(
    api_client, datasets, sharing_status, sees_public
):
    listed = _listed(api_client, sharing_status=sharing_status)
    assert set(listed) == (datasets["public"] if sees_public else set())
    assert len(listed) == len(set(listed))


@pytest.mark.django_db
def test_a_published_dataset_is_ordered_by_its_publication_date(
    api_client, example_authors
):
    """Not by its other dates, also where those are later; an unpublished one by
    the later of its two."""

    def at(year):
        return datetime(year, 6, 1, tzinfo=timezone.utc)

    user = UserFactory()
    original, published = _publish(user, "Published", example_authors)
    edited = SurfaceFactory(name="Edited", created_by=user)
    imported = SurfaceFactory(name="Imported", created_by=user)
    # `update` leaves the automatic dates alone
    Publication.objects.filter(surface=published).update(datetime=at(2021))
    Surface.objects.filter(pk=published.pk).update(created_at=at(2020), updated_at=at(2025))
    Surface.objects.filter(pk=original.pk).update(created_at=at(2019), updated_at=at(2019))
    Surface.objects.filter(pk=edited.pk).update(created_at=at(2020), updated_at=at(2022))
    # Created later than modified, as an import with a recorded date can be
    Surface.objects.filter(pk=imported.pk).update(created_at=at(2023), updated_at=at(2018))

    api_client.force_login(user)

    newest_first = [imported.id, edited.id, published.id, original.id]
    assert _listed(api_client, order="-date") == newest_first
    assert _listed(api_client, order="date") == newest_first[::-1]
    # With the groups, and with the versions collapsed, as the list asks
    assert _listed(
        api_client, order="-date", sharing_status="mine,shared,public", latest_versions="true"
    ) == newest_first
    assert _listed(api_client, order="-date", sharing_status="public") == [published.id]
