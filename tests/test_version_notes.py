"""Tests for publishing new versions of a dataset.

When a new version of an already published dataset is published, the user may
describe what changed (a change log), and the publish wizard prefills the
authors from the latest previous version, which it reads from the publication
API. See https://github.com/ContactEngineering/topobank-publication/issues/4.
"""

import pytest
from datacite import schema45
from django.shortcuts import reverse
from topobank.testing.factories import (SurfaceFactory, Topography1DFactory,
                                        UserFactory)

from topobank_publication.doi_mixin import DOICreationMixin
from topobank_publication.models import MAX_LEN_VERSION_NOTES, Publication
from topobank_publication.utils import PublicationException

DOI_NAME = "10.12345/ce-test"


@pytest.fixture
def surface(db, settings):
    settings.MIN_SECONDS_BETWEEN_SAME_SURFACE_PUBLICATIONS = None  # disable
    surface = SurfaceFactory(created_by=UserFactory())
    Topography1DFactory(surface=surface)
    return surface


def _publish(surface, authors, version_notes=""):
    return Publication.publish(
        surface, "cc0-1.0", surface.created_by, authors, version_notes=version_notes
    )


def _validate(metadata):
    return schema45.validate(
        {
            key: value
            for key, value in metadata.items()
            if key not in DOICreationMixin.DATACITE_API_ONLY_ATTRIBUTES
        }
    )


def test_version_notes_are_stored_for_new_version(surface, example_authors):
    _publish(surface, example_authors)
    pub = _publish(surface, example_authors, "  Added two measurements.\n")

    assert pub.version == 2
    assert pub.version_notes == "Added two measurements."


def test_version_notes_are_ignored_for_first_version(surface, example_authors):
    """The first version has no predecessor whose changes could be described."""
    pub = _publish(surface, example_authors, "Nothing to compare with.")

    assert pub.version == 1
    assert pub.version_notes == ""


def test_version_notes_default_to_empty(surface, example_authors):
    _publish(surface, example_authors)
    pub = Publication.publish(
        surface, "cc0-1.0", surface.created_by, example_authors
    )

    assert pub.version_notes == ""


def test_too_long_version_notes_are_rejected(surface, example_authors):
    _publish(surface, example_authors)
    with pytest.raises(PublicationException):
        _publish(surface, example_authors, "x" * (MAX_LEN_VERSION_NOTES + 1))
    assert Publication.objects.filter(original_surface=surface).count() == 1


def test_publish_endpoint_accepts_version_notes(
    api_client, surface, example_authors
):
    api_client.force_login(surface.created_by)
    data = {"surface": surface.id, "authors": example_authors, "license": "cc0-1.0"}

    response = api_client.post(reverse("publication:publish"), data, format="json")
    assert response.status_code == 200, response.reason_phrase

    response = api_client.post(
        reverse("publication:publish"),
        {**data, "version_notes": "Replaced a faulty measurement."},
        format="json",
    )
    assert response.status_code == 200, response.reason_phrase

    pub = Publication.objects.get(original_surface=surface, version=2)
    assert pub.version_notes == "Replaced a faulty measurement."


def test_publish_endpoint_rejects_non_text_version_notes(
    api_client, surface, example_authors
):
    api_client.force_login(surface.created_by)
    response = api_client.post(
        reverse("publication:publish"),
        {
            "surface": surface.id,
            "authors": example_authors,
            "license": "cc0-1.0",
            "version_notes": {"not": "text"},
        },
        format="json",
    )
    assert response.status_code == 400
    assert not Publication.objects.filter(original_surface=surface).exists()


def test_latest_version_authors_and_notes_are_readable(
    api_client, surface, example_authors
):
    """The publish wizard prefills the authors from the latest version.

    It asks the publication API for the publications of the original dataset,
    which are listed newest version first.
    """
    _publish(surface, [{"first_name": "Old", "last_name": "Author", "affiliations": []}])
    _publish(surface, example_authors, "Added a measurement.")

    api_client.force_login(surface.created_by)
    response = api_client.get(
        reverse("publication:publication-api-list"),
        {"original_surface": surface.id, "limit": 1},
    )
    assert response.status_code == 200
    latest = response.data["results"][0]
    assert latest["version"] == 2
    assert latest["version_notes"] == "Added a measurement."
    assert [(a["first_name"], a["last_name"]) for a in latest["authors_json"]] == [
        (a["first_name"], a["last_name"]) for a in example_authors
    ]
    assert latest["authors_json"][1]["affiliations"][0]["ror_id"] == "0245cg223"


def test_datacite_metadata_describes_changes(surface, example_authors):
    _publish(surface, example_authors)
    pub = _publish(surface, example_authors, "Added a measurement.")

    metadata = pub.get_datacite_metadata(DOI_NAME)

    assert metadata["descriptions"] == [
        {"descriptionType": "Abstract", "description": surface.description},
        {"descriptionType": "Other", "description": "Added a measurement."},
    ]
    assert _validate(metadata)


def test_datacite_metadata_without_changes_has_only_abstract(
    surface, example_authors
):
    _publish(surface, example_authors)
    pub = _publish(surface, example_authors)

    metadata = pub.get_datacite_metadata(DOI_NAME)

    assert [d["descriptionType"] for d in metadata["descriptions"]] == ["Abstract"]
    assert _validate(metadata)
