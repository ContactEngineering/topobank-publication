"""
Open-format copies of the measurements of a published dataset.

Measurements are uploaded in whatever format the instrument wrote, which is
often proprietary. Processing writes a copy of the heights as NetCDF next to
each of them. For a published dataset that copy is what makes the data readable
without the vendor's format reader, so it is offered for download per
measurement and bundled in the container.

A copy only counts while it is current, i.e. while it holds the heights the
metadata of the measurement describes.
"""

import zipfile

from django.db.models import Exists, F, OuterRef
from django.utils.text import slugify
from topobank.files.models import Manifest
from topobank.manager.import_zip import load_container_metadata
from topobank_file_processing.files import SQUEEZED_FILENAME

# Media type of the copies.
NETCDF_MIME_TYPE = "application/x-netcdf"


def netcdf_filename(publication, measurement):
    """Name under which the NetCDF copy of a measurement is downloaded."""
    name = slugify(measurement.name) or "measurement"
    return f"ce-{publication.short_url}-{measurement.pk}-{name}.nc"


def netcdf_copies(publication, limit=None):
    """
    Find the current NetCDF copies of the measurements of a publication.

    Parameters
    ----------
    publication : Publication
        The publication whose measurements to look at.
    limit : int, optional
        Find at most this many, without loading the other measurements.

    Returns
    -------
    list of (Topography, Manifest)
        The measurements that have a current copy, each with the file holding
        it, in the order measurements are listed everywhere else.
    """
    # Only measurements with a copy are loaded, so that the limit counts those
    measurements = list(
        publication.surface.topography_set.filter(
            Exists(
                Manifest.objects.filter(
                    folder_id=OuterRef("derived_id"), filename=SQUEEZED_FILENAME
                )
            ),
            derived_version=F("data_version"),
        )[:limit]
    )
    copies = {
        manifest.folder_id: manifest
        for manifest in Manifest.objects.filter(
            folder_id__in=[measurement.derived_id for measurement in measurements],
            filename=SQUEEZED_FILENAME,
        )
    }
    return [
        (measurement, copies[measurement.derived_id])
        for measurement in measurements
        if measurement.derived_id in copies
    ]


def measurements_without_netcdf_copy(publication):
    """
    Find the measurements of a publication that have no current NetCDF copy.

    Parameters
    ----------
    publication : Publication
        The publication whose measurements to look at.

    Returns
    -------
    list of Topography
        The measurements lacking a current copy.
    """
    have = {measurement.pk for measurement, _ in netcdf_copies(publication)}
    return [
        measurement
        for measurement in publication.surface.topography_set.all()
        if measurement.pk not in have
    ]


def container_holds_netcdf_copies(publication):
    """
    Check whether the container of a publication holds all NetCDF copies.

    Reads the table of contents of the stored archive, which is the only record
    of what went into it. Containers of either metadata layout are understood,
    the current `index.json` and the legacy `meta.yml`.

    Parameters
    ----------
    publication : Publication
        The publication whose container to inspect. It must have one.

    Returns
    -------
    bool
        True if the container names a NetCDF copy for every measurement in it
        and holds each of the files it names.
    """
    with publication.container.open("rb") as stored, zipfile.ZipFile(stored) as zf:
        names = set(zf.namelist())
        meta = load_container_metadata(zf)
    for surface in meta.surfaces:
        for measurement in surface.topographies:
            copy = measurement.datafile.squeezed_netcdf
            if copy is None or copy not in names:
                return False
    return True
