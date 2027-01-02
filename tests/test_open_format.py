"""Tests for the open-format copies of published measurements.

A published container holds the files as the instruments wrote them. The
NetCDF copy of each measurement is what can be read without the vendor's
format reader, see
https://github.com/ContactEngineering/topobank-publication/issues/21.
"""

import io
import json
import zipfile

import numpy as np
import pytest
import yaml
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.urls import reverse
from SurfaceTopography import Topography
from topobank.testing.factories import (SurfaceFactory, Topography1DFactory,
                                        Topography2DFactory, UserFactory)

from topobank_publication.models import Publication
from topobank_publication.open_format import (container_holds_netcdf_copies,
                                              measurements_without_netcdf_copy,
                                              netcdf_copies)
from topobank_publication.schema_org import schema_org_dataset


@pytest.fixture
def processed_pub(db, example_authors, django_capture_on_commit_callbacks):
    """A publication of two measurements that have been processed."""
    user = UserFactory()
    surface = SurfaceFactory(created_by=user, name="Processed dataset")
    Topography1DFactory(surface=surface)
    Topography2DFactory(surface=surface)
    # Processing is queued on commit, so the copies only exist once the
    # callbacks have run.
    with django_capture_on_commit_callbacks(execute=True):
        publication = Publication.publish(surface, "cc0-1.0", user, example_authors)
    return publication


def _measurement_url(publication, measurement):
    return reverse(
        "publication:download-measurement-netcdf",
        kwargs={
            "short_url": publication.short_url,
            "measurement_id": measurement.pk,
        },
    )


def _outdate(measurement):
    """Make the derived files of a measurement out of date."""
    type(measurement).objects.filter(pk=measurement.pk).update(
        derived_version=measurement.derived_version - 1
    )


@pytest.mark.django_db
def test_every_processed_measurement_has_a_copy(processed_pub):
    copies = netcdf_copies(processed_pub)

    assert [measurement for measurement, _ in copies] == list(
        processed_pub.surface.topography_set.all()
    )
    assert all(copy.filename.endswith(".nc") for _, copy in copies)
    assert measurements_without_netcdf_copy(processed_pub) == []


@pytest.mark.django_db
def test_outdated_copy_does_not_count(processed_pub):
    measurement = processed_pub.surface.topography_set.first()
    _outdate(measurement)

    assert measurement not in [m for m, _ in netcdf_copies(processed_pub)]
    assert measurements_without_netcdf_copy(processed_pub) == [measurement]


@pytest.mark.django_db
def test_copy_is_downloadable_by_anonymous_visitors(client, processed_pub):
    measurement = processed_pub.surface.topography_set.first()

    response = client.get(_measurement_url(processed_pub, measurement))

    assert response.status_code == 200
    assert response["Content-Type"] == "application/x-netcdf"
    assert response["Content-Disposition"].endswith('.nc"')
    # NetCDF 3 ("CDF") or NetCDF 4, which is HDF5
    # Streamed, not read into memory first
    assert response.streaming
    content = b"".join(response.streaming_content)
    assert content[:3] in (b"CDF", b"\x89HD")
    assert 'rel="cite-as"' in response["Link"] or 'rel="describedby"' in response["Link"]


@pytest.mark.django_db
def test_download_redirects_to_storage_with_s3(client, settings, processed_pub):
    settings.USE_S3_STORAGE = True
    measurement = processed_pub.surface.topography_set.first()

    response = client.get(_measurement_url(processed_pub, measurement))

    assert response.status_code == 302
    assert "squeezed.nc" in response["Location"]


@pytest.mark.django_db
def test_measurement_of_another_dataset_is_not_found(client, processed_pub, example_pub):
    foreign = example_pub.surface.topography_set.first()

    response = client.get(_measurement_url(processed_pub, foreign))

    assert response.status_code == 404


@pytest.mark.django_db
def test_measurement_without_current_copy_is_not_found(client, processed_pub):
    measurement = processed_pub.surface.topography_set.first()
    _outdate(measurement)

    response = client.get(_measurement_url(processed_pub, measurement))

    assert response.status_code == 404


@pytest.mark.django_db
def test_copy_missing_in_storage_is_not_found(client, processed_pub):
    measurement, copy = netcdf_copies(processed_pub)[0]
    copy.file.storage.delete(copy.file.name)

    response = client.get(_measurement_url(processed_pub, measurement))

    assert response.status_code == 404


@pytest.mark.django_db
def test_limit_counts_measurements_with_a_copy(processed_pub):
    first, second = processed_pub.surface.topography_set.all()
    assert [m for m, _ in netcdf_copies(processed_pub, limit=1)] == [first]

    _outdate(first)
    assert [m for m, _ in netcdf_copies(processed_pub, limit=1)] == [second]


@pytest.mark.django_db
def test_copies_are_listed_as_downloads(rf, processed_pub):
    described = schema_org_dataset(processed_pub, rf.get("/go/abcde/"))

    container, *measurements = described["distribution"]
    assert container["encodingFormat"] == "application/zip"
    assert len(measurements) == 2
    for distribution, (measurement, copy) in zip(
        measurements, netcdf_copies(processed_pub)
    ):
        assert distribution["@type"] == "DataDownload"
        assert distribution["name"] == measurement.name
        assert distribution["encodingFormat"] == "application/x-netcdf"
        assert distribution["contentUrl"].endswith(
            _measurement_url(processed_pub, measurement)
        )
        assert distribution["contentSize"] == f"{copy.size_bytes} bytes"


@pytest.mark.django_db
def test_number_of_listed_downloads_is_bounded(rf, mocker, processed_pub):
    mocker.patch("topobank_publication.schema_org.MAX_MEASUREMENT_DISTRIBUTIONS", 1)

    described = schema_org_dataset(processed_pub, rf.get("/go/abcde/"))

    assert len(described["distribution"]) == 2


@pytest.mark.django_db
def test_unprocessed_measurements_are_not_listed(rf, processed_pub):
    for measurement in processed_pub.surface.topography_set.all():
        _outdate(measurement)

    described = schema_org_dataset(processed_pub, rf.get("/go/abcde/"))

    assert len(described["distribution"]) == 1


def _bundled_copies(zf):
    """Names of the NetCDF copies in a container, as its metadata states them;
    other NetCDF files are what users uploaded."""
    names = zf.namelist()
    if "index.json" in names:
        meta = json.loads(zf.read("index.json"))
    else:
        meta = yaml.safe_load(zf.read("meta.yml"))
    return {
        measurement["datafile"].get("squeezed-netcdf")
        for surface in meta["surfaces"]
        for measurement in surface["topographies"]
    } - {None}


def _store_container_without_copies(publication, legacy=False):
    """Replace the container by one as built before copies were bundled.

    With `legacy`, the metadata is in `meta.yml`, as older versions wrote it.
    """
    publication.renew_container()
    with publication.container.open("rb") as stored:
        original = zipfile.ZipFile(io.BytesIO(stored.read()))
    copies = _bundled_copies(original)
    stripped = io.BytesIO()
    with zipfile.ZipFile(stripped, "w") as zf:
        for name in original.namelist():
            if name in copies:
                continue
            content = original.read(name)
            if name == "index.json":
                meta = json.loads(content)
                for surface in meta["surfaces"]:
                    for measurement in surface["topographies"]:
                        measurement["datafile"].pop("squeezed-netcdf", None)
                content = json.dumps(meta)
                if legacy:
                    name, content = "meta.yml", yaml.safe_dump(meta)
            zf.writestr(name, content)
    stripped.seek(0)
    publication.container.delete(save=False)
    publication.container.save(publication.container_storage_path, stripped)


@pytest.mark.django_db
def test_new_container_holds_a_copy_of_every_measurement(processed_pub):
    processed_pub.renew_container()

    assert container_holds_netcdf_copies(processed_pub)
    with processed_pub.container.open("rb") as stored:
        names = zipfile.ZipFile(stored).namelist()
    assert len([name for name in names if name.endswith(".nc")]) == 2


@pytest.mark.django_db
def test_old_container_is_recognised(processed_pub):
    _store_container_without_copies(processed_pub)

    assert not container_holds_netcdf_copies(processed_pub)


@pytest.mark.django_db
def test_legacy_container_is_recognised(processed_pub):
    _store_container_without_copies(processed_pub, legacy=True)
    with processed_pub.container.open("rb") as stored:
        names = zipfile.ZipFile(stored).namelist()
    assert "meta.yml" in names and "index.json" not in names

    assert not container_holds_netcdf_copies(processed_pub)


@pytest.mark.django_db
def test_copies_are_added_to_a_legacy_container_with_doi(processed_pub):
    _store_container_without_copies(processed_pub, legacy=True)
    processed_pub.doi_name = "10.12345/ce-abcde"
    processed_pub.doi_state = Publication.DOI_STATE_FINDABLE
    processed_pub.save()

    call_command("renew_containers", "--add-open-format-copies")

    processed_pub.refresh_from_db()
    assert container_holds_netcdf_copies(processed_pub)


@pytest.mark.django_db
def test_an_uploaded_netcdf_file_is_kept(
    tmp_path, example_authors, django_capture_on_commit_callbacks
):
    """A NetCDF file somebody uploaded is an original, not a copy."""
    path = tmp_path / "upload.nc"
    heights = np.arange(100, dtype=float).reshape(10, 10)
    Topography(heights, (1.0, 1.0), unit="um").to_netcdf(str(path))
    user = UserFactory()
    surface = SurfaceFactory(created_by=user)
    measurement = Topography2DFactory(surface=surface)
    measurement.datafile.filename = "upload.nc"
    measurement.datafile.save_file(ContentFile(path.read_bytes()))
    measurement.refresh_cache()
    with django_capture_on_commit_callbacks(execute=True):
        publication = Publication.publish(surface, "cc0-1.0", user, example_authors)
    _store_container_without_copies(publication)
    original = _original_files(publication)
    assert path.read_bytes() in original.values()

    call_command("renew_containers", "--add-open-format-copies")

    publication.refresh_from_db()
    assert container_holds_netcdf_copies(publication)
    assert _original_files(publication) == original


@pytest.fixture
def old_pub_with_doi(processed_pub):
    """A publication with a DOI whose container predates the copies."""
    _store_container_without_copies(processed_pub)
    processed_pub.doi_name = "10.12345/ce-abcde"
    processed_pub.doi_state = Publication.DOI_STATE_FINDABLE
    processed_pub.save()
    return processed_pub


@pytest.mark.django_db
def test_container_with_doi_is_left_alone_by_default(old_pub_with_doi):
    call_command("renew_containers")

    assert not container_holds_netcdf_copies(old_pub_with_doi)


def _original_files(publication):
    """Contents of the container other than metadata and NetCDF copies."""
    with publication.container.open("rb") as stored, zipfile.ZipFile(stored) as zf:
        copies = _bundled_copies(zf)
        return {
            name: zf.read(name)
            for name in zf.namelist()
            if name not in ("index.json", "meta.yml")
            and not name.startswith("other/datacite-")
            and name not in copies
        }


@pytest.mark.django_db
def test_copies_are_added_to_a_container_with_doi_on_request(old_pub_with_doi):
    original = _original_files(old_pub_with_doi)
    assert len(original) >= 2  # at least the data file of each measurement

    call_command("renew_containers", "--add-open-format-copies")

    old_pub_with_doi.refresh_from_db()
    assert container_holds_netcdf_copies(old_pub_with_doi)
    # The files that were published are the same, under the same names
    assert _original_files(old_pub_with_doi) == original


@pytest.mark.django_db
def test_complete_container_with_doi_is_not_rebuilt(mocker, old_pub_with_doi):
    old_pub_with_doi.renew_container()
    renew = mocker.patch("topobank_publication.models.Publication.renew_container")

    call_command("renew_containers", "--add-open-format-copies")

    renew.assert_not_called()


@pytest.mark.django_db
def test_container_is_not_rebuilt_while_a_copy_is_missing(mocker, old_pub_with_doi):
    _outdate(old_pub_with_doi.surface.topography_set.first())
    renew = mocker.patch("topobank_publication.models.Publication.renew_container")

    call_command("renew_containers", "--add-open-format-copies")

    renew.assert_not_called()


@pytest.mark.django_db
def test_dry_run_rebuilds_nothing(old_pub_with_doi):
    call_command("renew_containers", "--add-open-format-copies", "--dry-run")

    assert not container_holds_netcdf_copies(old_pub_with_doi)


@pytest.mark.django_db
@pytest.mark.parametrize("missing_container", [False, True])
def test_publication_without_doi_is_left_alone_while_a_copy_is_missing(
    mocker, processed_pub, missing_container
):
    """The option leaves publications with a missing or outdated copy alone,
    also those without a DOI or without a container."""
    processed_pub.renew_container()
    if missing_container:
        processed_pub.container.delete(save=True)
    _outdate(processed_pub.surface.topography_set.first())
    renew = mocker.patch("topobank_publication.models.Publication.renew_container")

    call_command("renew_containers", "--add-open-format-copies")
    renew.assert_not_called()

    # Without the option, these are renewed as before
    call_command("renew_containers")
    renew.assert_called_once()
