"""
schema.org representation of a published dataset.

The DataCite record of a publication is only reachable through DataCite. This
module builds the equivalent description as schema.org JSON-LD, which can be
served directly from this application and embedded in its landing pages. It is
the vocabulary generic harvesters understand, from FAIR assessment tools to
Google Dataset Search.

See https://schema.org/Dataset and
https://developers.google.com/search/docs/appearance/structured-data/dataset.
"""

from django.conf import settings
from django.urls import reverse

from .models import DEFAULT_KEYWORDS
from .open_format import NETCDF_MIME_TYPE, netcdf_copies

# Language of the descriptive metadata. The application is English-only, as is
# all of its guidance to authors.
METADATA_LANGUAGE = "en"

# MIME type of the published container archive, as served by the download view.
CONTAINER_MIME_TYPE = "application/zip"

# Largest number of per-measurement downloads listed. The description is
# embedded in every landing page, and a dataset can hold hundreds of
# measurements; the container always holds all of them.
MAX_MEASUREMENT_DISTRIBUTIONS = 100

# Media type this description is served as.
JSONLD_CONTENT_TYPE = "application/ld+json"

CATALOG = {
    "@type": "DataCatalog",
    "name": "contact.engineering",
    "url": "https://contact.engineering/",
}

# Vocabularies used next to schema.org. Harvesters that grade semantic
# interoperability discount schema.org as the vocabulary everyone uses and look
# for terms from other registered ones. Each prefix below is used for statements
# schema.org either cannot make or makes less precisely: access rights as a
# controlled term (Dublin Core), provenance (PROV) and the exact size of the
# download (DCAT).
VOCABULARIES = {
    "dct": "http://purl.org/dc/terms/",
    "dcat": "http://www.w3.org/ns/dcat#",
    "prov": "http://www.w3.org/ns/prov#",
}

CONTEXT = ["https://schema.org", VOCABULARIES]

# Open access, as a term of the COAR access rights vocabulary. Says the same as
# the `openAccess` rights entry of the DataCite record.
OPEN_ACCESS_URI = "http://purl.org/coar/access_right/c_abf2"

# DCAT names a media type by its entry in the IANA registry.
IANA_MEDIA_TYPES = "https://www.iana.org/assignments/media-types/"

XSD_DATETIME = "http://www.w3.org/2001/XMLSchema#dateTime"

PUBLISHER = {
    "@type": "Organization",
    "name": "contact.engineering",
    "url": "https://contact.engineering/",
}


def _creators(publication):
    """Build the list of schema.org Persons who authored the dataset."""
    creators = []
    for author in publication.authors_json:
        creator = {
            "@type": "Person",
            "name": f"{author['first_name']} {author['last_name']}",
            "givenName": author["first_name"],
            "familyName": author["last_name"],
        }
        if author.get("orcid_id"):
            creator["@id"] = f"https://orcid.org/{author['orcid_id']}"
            creator["identifier"] = f"https://orcid.org/{author['orcid_id']}"

        affiliations = []
        for affiliation in author.get("affiliations") or []:
            organization = {"@type": "Organization", "name": affiliation["name"]}
            if affiliation.get("ror_id"):
                organization["@id"] = f"https://ror.org/{affiliation['ror_id']}"
            affiliations.append(organization)
        if affiliations:
            creator["affiliation"] = affiliations

        creators.append(creator)
    return creators


def _keywords(publication):
    """Build the keyword list from the dataset tags."""
    tags = [tag.name for tag in publication.surface.tags.all()]
    return list(DEFAULT_KEYWORDS) + tags


def _collections(publication):
    """Build the list of collections this publication is part of."""
    return [
        {
            "@type": "Collection",
            "@id": collection.doi_url,
            "name": collection.title,
        }
        for collection in publication.publication_collection.exclude(
            doi_name=""
        ).order_by("pk")
    ]


def _distribution(publication, download_url):
    """Build the description of the downloadable container archive."""
    distribution = {
        "@type": "DataDownload",
        "contentUrl": download_url,
        "encodingFormat": CONTAINER_MIME_TYPE,
        "dcat:downloadURL": {"@id": download_url},
        "dcat:mediaType": {"@id": IANA_MEDIA_TYPES + CONTAINER_MIME_TYPE},
    }
    # The container is built asynchronously after publication, so its size is
    # unknown until then.
    size = publication.container_size
    if size is not None:
        distribution["contentSize"] = f"{size} bytes"
        distribution["dcat:byteSize"] = size
    return distribution


def _measurement_distributions(publication, request):
    """
    Build the descriptions of the per-measurement downloads.

    The container holds the files as the instruments wrote them, often in a
    proprietary format, and is one large archive. These are the same heights,
    one measurement at a time, in an open format.
    """
    copies = netcdf_copies(publication, limit=MAX_MEASUREMENT_DISTRIBUTIONS)
    distributions = []
    for measurement, copy in copies:
        url = request.build_absolute_uri(
            reverse(
                "publication:download-measurement-netcdf",
                kwargs={
                    "short_url": publication.short_url,
                    "measurement_id": measurement.pk,
                },
            )
        )
        distribution = {
            "@type": "DataDownload",
            "name": measurement.name,
            "contentUrl": url,
            "encodingFormat": NETCDF_MIME_TYPE,
            "dcat:downloadURL": {"@id": url},
            "dcat:mediaType": {"@id": IANA_MEDIA_TYPES + NETCDF_MIME_TYPE},
        }
        if copy.size_bytes is not None:
            distribution["contentSize"] = f"{copy.size_bytes} bytes"
            distribution["dcat:byteSize"] = copy.size_bytes
        distributions.append(distribution)
    return distributions


def _variables_measured(publication):
    """
    Build the list of quantities the dataset holds.

    Every measurement of a dataset is a map or a profile of surface height, so
    that is the one variable there is. The unit is only stated if all
    measurements agree on it; one whose unit is unknown agrees with nothing.
    """
    variable = {
        "@type": "PropertyValue",
        "name": "height",
        "description": "Surface height as a function of lateral position",
    }
    units = set(
        publication.surface.topography_set.values_list("unit", flat=True).distinct()
    )
    if len(units) == 1 and None not in units:
        variable["unitText"] = units.pop()
    return [variable]


def _provenance(publication):
    """Build the PROV statements on who made the dataset and when."""
    provenance = {
        # The published dataset is a frozen copy, made when it was published.
        "prov:generatedAtTime": {
            "@value": publication.datetime.isoformat(),
            "@type": XSD_DATETIME,
        },
    }
    agents = [
        {"@id": f"https://orcid.org/{author['orcid_id']}"}
        for author in publication.authors_json
        if author.get("orcid_id")
    ]
    if agents:
        provenance["prov:wasAttributedTo"] = agents
    return provenance


def schema_org_dataset(publication, request):
    """
    Build the schema.org Dataset description of a publication.

    Parameters
    ----------
    publication : Publication
        The publication to describe.
    request : HttpRequest
        Request used to turn the routes of this application into absolute URLs.

    Returns
    -------
    dict
        JSON-LD document describing the publication as a schema.org Dataset.
    """
    surface = publication.surface
    license_infos = settings.CC_LICENSE_INFOS[publication.license]

    landing_page = request.build_absolute_uri(publication.get_absolute_url())
    download_url = request.build_absolute_uri(
        reverse(
            "publication:download-container",
            kwargs={"short_url": publication.short_url},
        )
    )
    # A DOI is the better identifier, but a publication whose DOI creation is
    # still pending has none, in which case the landing page has to serve as
    # the identifier.
    identifier = publication.doi_url or landing_page

    dataset = {
        "@context": CONTEXT,
        "@type": "Dataset",
        "@id": identifier,
        "identifier": identifier,
        "url": landing_page,
        "name": surface.name,
        "version": str(publication.version),
        "datePublished": publication.datetime.isoformat(),
        "inLanguage": METADATA_LANGUAGE,
        "keywords": _keywords(publication),
        "creator": _creators(publication),
        "publisher": PUBLISHER,
        "provider": PUBLISHER,
        "includedInDataCatalog": CATALOG,
        "license": license_infos["legal_code_url"],
        # Access conditions are a different statement from the license: the
        # license says what may be done with the data, these say whether it can
        # be obtained at all.
        "isAccessibleForFree": True,
        "conditionsOfAccess": "open access",
        "dct:accessRights": {"@id": OPEN_ACCESS_URI},
        # Where the data itself can be downloaded. Without this, the document
        # describes the landing page only and gives no route to the data.
        "distribution": [
            _distribution(publication, download_url),
            *_measurement_distributions(publication, request),
        ],
        # What the data is a measurement of.
        "variableMeasured": _variables_measured(publication),
    }
    dataset.update(_provenance(publication))

    if surface.description:
        dataset["description"] = surface.description

    if publication.doi_url:
        # The landing page and the DOI denote the same dataset.
        dataset["sameAs"] = publication.doi_url

    collections = _collections(publication)
    if collections:
        dataset["isPartOf"] = collections

    return dataset
