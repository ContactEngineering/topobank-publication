"""
Tests that a publication keeps its DOI, and gets back one that was lost.

Publishing registers the DOI in the request while a task builds the container. Each
has its own copy of the publication, and must not write back the other's fields.
"""

import pytest
from datacite.errors import DataCiteForbiddenError, DataCiteNotFoundError
from django.core.management import call_command

from topobank_publication.models import Publication
from topobank_publication.testing.factories import PublicationFactory
from topobank_publication.utils import DOICreationException

CLIENT = "topobank_publication.doi_mixin.DataCiteRESTClient"


@pytest.fixture
def export(mocker):
    return mocker.patch(
        "topobank.manager.export_zip.export_container_zip",
        side_effect=lambda file, surfaces: file.write(b"container"),
    )


def register(pub):
    pub._save_doi_info("10.12345/ce-abc", {"a": 1}, "findable")


def assert_complete(pub):
    pub.refresh_from_db()
    assert pub.doi_name == "10.12345/ce-abc"
    assert pub.doi_state == "findable"
    assert pub.datacite_json == {"a": 1}
    assert pub.container.read() == b"container"


def test_building_the_container_keeps_a_doi_saved_meanwhile(export):
    in_request = PublicationFactory()
    in_task = Publication.objects.get(pk=in_request.pk)

    register(in_request)
    in_task.renew_container()

    assert_complete(in_request)


def test_saving_the_doi_keeps_a_container_built_meanwhile(export):
    in_request = PublicationFactory()
    in_task = Publication.objects.get(pk=in_request.pk)

    in_task.renew_container()
    register(in_request)

    assert_complete(in_request)


@pytest.fixture
def lost(mocker):
    """A publication without DOI, and the DataCite client that looks it up."""
    pub = PublicationFactory()
    assert pub.doi_name == ""
    client = mocker.patch(CLIENT).return_value
    client.get_metadata.return_value = {"url": pub.get_full_url(), "state": "findable"}
    return pub, client


def test_a_registered_doi_is_recorded_and_not_created_again(lost, settings):
    pub, client = lost

    call_command("complete_dois", do_it=True)

    pub.refresh_from_db()
    assert pub.doi_name == f"{settings.PUBLICATION_DOI_PREFIX}/ce-{pub.short_url}"
    assert pub.doi_state == "findable"
    # Nothing but the lookup reaches DataCite
    assert [call[0] for call in client.method_calls] == ["get_metadata"]


@pytest.mark.parametrize(
    "lookup, outcome",
    [
        ({}, "already registered, would be recorded"),
        ({"side_effect": DataCiteNotFoundError()}, "not registered, would be created"),
        ({"return_value": {"url": "https://example.org/", "state": "findable"}}, "failed: "),
    ],
)
def test_a_dry_run_says_what_would_be_done_and_changes_nothing(
    lost, capsys, mocker, lookup, outcome
):
    pub, client = lost
    client.get_metadata.configure_mock(**lookup)
    create = mocker.patch.object(Publication, "create_doi")

    call_command("complete_dois")

    line = f"{pub.short_url}  {pub.get_expected_doi_name()}  {outcome}"
    assert line in capsys.readouterr().out
    create.assert_not_called()
    pub.refresh_from_db()
    assert pub.doi_name == ""
    assert [call[0] for call in client.method_calls] == ["get_metadata"]


def test_a_doi_unknown_to_datacite_is_created(lost, mocker):
    pub, client = lost
    client.get_metadata.side_effect = DataCiteNotFoundError()
    create = mocker.patch.object(Publication, "create_doi")

    call_command("complete_dois", do_it=True)

    create.assert_called_once()


def test_a_doi_of_something_else_is_not_recorded(lost):
    pub, client = lost
    client.get_metadata.return_value["url"] = "https://example.org/go/other"

    with pytest.raises(DOICreationException, match="points to"):
        pub.adopt_existing_doi()

    pub.refresh_from_db()
    assert pub.doi_name == ""


def test_a_failed_lookup_creates_nothing(lost, mocker):
    pub, client = lost
    client.get_metadata.side_effect = DataCiteForbiddenError()
    create = mocker.patch.object(Publication, "create_doi")

    call_command("complete_dois", do_it=True)

    create.assert_not_called()
    pub.refresh_from_db()
    assert pub.doi_name == ""
