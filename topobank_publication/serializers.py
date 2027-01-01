from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.reverse import reverse
from topobank_rest_api.supplib.serializers import permission_of_user

from .models import CITATION_FORMAT_FLAVORS, Publication, PublicationCollection


class PublicPublisherSerializer(serializers.Serializer):
    """Minimal, public-safe representation of a publisher.

    The publication API is readable by anonymous users, so the publisher must
    only expose non-sensitive fields. This deliberately serializes just the
    public name/username and ORCID information and must NOT include email,
    is_staff, date_joined or any other private user field (as the full
    UserSerializer would).
    """

    name = serializers.CharField(read_only=True)
    username = serializers.CharField(read_only=True)
    orcid_id = serializers.SerializerMethodField()
    orcid_uri = serializers.SerializerMethodField()

    def get_orcid_id(self, obj) -> str:
        return getattr(obj, "orcid_id", None)

    def get_orcid_uri(self, obj) -> str:
        orcid_id = getattr(obj, "orcid_id", None)
        return f"https://orcid.org/{orcid_id}" if orcid_id else None


class PublicationSerializer(serializers.HyperlinkedModelSerializer):
    class Meta:
        model = Publication
        fields = [
            "url",
            "id",
            "short_url",
            "surface",
            "original_surface",
            "publisher",
            "publisher_orcid_id",
            "version",
            "version_notes",
            "datetime",
            "license",
            "authors_json",
            "datacite_json",
            "doi_name",
            "doi_state",
            "citation",
            "has_access_to_original_surface",
            "download_url",
            "async_download_url",
        ]

    url = serializers.HyperlinkedIdentityField(
        view_name="publication:publication-api-detail", read_only=True
    )
    surface = serializers.HyperlinkedRelatedField(
        view_name="manager:surface-api-detail", read_only=True
    )
    original_surface = serializers.HyperlinkedRelatedField(
        view_name="manager:surface-api-detail", read_only=True
    )
    publisher = PublicPublisherSerializer(read_only=True)
    citation = serializers.SerializerMethodField()
    has_access_to_original_surface = serializers.SerializerMethodField()
    download_url = serializers.SerializerMethodField()
    async_download_url = serializers.SerializerMethodField()

    def get_citation(self, obj):
        d = {}
        for flavor in CITATION_FORMAT_FLAVORS:
            d[flavor] = obj.get_citation(flavor)
        return d

    def get_has_access_to_original_surface(self, obj):
        if obj.original_surface:
            # Any permission includes viewing. The versions of a dataset share
            # their original, so this is looked up once for all of them.
            return permission_of_user(self.context, obj.original_surface) is not None
        return False

    @extend_schema_field(serializers.CharField())
    def get_download_url(self, obj):
        """URL of the archived container for this publication."""
        return reverse(
            "publication:download-container",
            kwargs={"short_url": obj.short_url},
            request=self.context["request"],
        )

    def get_async_download_url(self, obj):
        """URL that starts building a ZIP container of the published dataset.

        Named `async_download_url` because it has to be POSTed to and returns a
        container whose task state is then polled; the archive is built by a
        Celery worker. Used when there is no archived container to serve; see
        `topobank.manager.tasks.import_container_from_url` for a client that
        prefers `download_url` and falls back to this one.
        """
        return reverse(
            "manager:surface-download-v2",
            kwargs={"surface_ids": str(obj.surface.id)},
            request=self.context["request"],
        )


class PublicationSummarySerializer(PublicationSerializer):
    """Compact publication summary embedded in v2 surface responses.

    Carries what a dataset list row shows — DOI, license, authors, date,
    version and the download route — so listing surfaces requires no follow-up
    request per published dataset. `citation` and `datacite_json` are left to
    the full serializer; they are detail-page material.
    """

    class Meta(PublicationSerializer.Meta):
        fields = [
            "url",
            "id",
            "original_surface",
            "version",
            "datetime",
            "license",
            "authors_json",
            "doi_name",
            "download_url",
        ]


class PublicationCollectionSerializer(serializers.HyperlinkedModelSerializer):
    class Meta:
        model = PublicationCollection
        fields = [
            "id",
            "url",
            "doi_name",
            "title",
            "description",
            "short_url",
            "publisher",
            "publications",
        ]

    url = serializers.HyperlinkedIdentityField(
        view_name="publication:publication-collection-api-detail", read_only=True
    )
    publisher = PublicPublisherSerializer(read_only=True)
    publications = serializers.HyperlinkedRelatedField(
        view_name="publication:publication-api-detail", many=True, read_only=True
    )
