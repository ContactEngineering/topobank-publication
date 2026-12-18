import logging

from django.core.management.base import BaseCommand

from topobank_publication.models import Publication
from topobank_publication.open_format import (container_holds_netcdf_copies,
                                              measurements_without_netcdf_copy)

_log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = """Renew container files for published surfaces.

    Containers for published surfaces with DOI will *not* be
    recreated. These containers should not change any more.

    However, if a container for a surface with DOI is missing,
    it will be created.

    The one exception has to be asked for with --add-open-format-copies:
    a container that does not hold a NetCDF copy of each of its
    measurements is rebuilt to include them, DOI or not. The data
    files it already holds are bundled again unchanged. Its size
    changes, so update the DOI metadata afterwards.
    """

    def add_arguments(self, parser):

        parser.add_argument(
            '--dry-run',
            action='store_true',
            dest='dry_run',
            help='Just traverse publications and show what would be done.',
        )

        parser.add_argument(
            '--add-open-format-copies',
            action='store_true',
            dest='add_open_format_copies',
            help='Also rebuild containers of publications with a DOI that lack '
                 'the NetCDF copy of a measurement. Publications with a '
                 'measurement whose copy is missing or out of date are left '
                 'alone, with or without a DOI; reprocess those first '
                 '(reprocess_outdated).',
        )

    def _open_format_copies_ready(self, pub):
        """Whether every measurement of a publication has a current NetCDF copy."""
        without_copy = measurements_without_netcdf_copy(pub)
        if without_copy:
            self.stdout.write(self.style.WARNING(
                f"Leaving publication '{pub.short_url}' alone: "
                f"{len(without_copy)} of its measurements have no current "
                f"NetCDF copy. Reprocess them first."))
            return False
        return True

    def _container_lacks_netcdf_copies(self, pub):
        """Whether a container lacks NetCDF copies that could now be added."""
        try:
            return not container_holds_netcdf_copies(pub)
        except Exception as exc:
            _log.warning(
                f"Could not read the container of publication "
                f"'{pub.short_url}' (id {pub.id}), reason: {exc}. "
                f"Leaving it alone.")
            return False

    def handle(self, *args, **options):

        num_failed = 0
        num_success = 0
        num_skipped = 0
        num_with = 0
        num_without = 0

        num_total = Publication.objects.count()

        for pub_idx, pub in enumerate(Publication.objects.order_by('datetime')):

            #
            # Determining whether a container exists does a storage `.size` HEAD
            # request (see Publication.has_container). If the underlying object is
            # missing/unreachable this must not abort the whole run - treat it as
            # "no container" so it gets (re)created below.
            #
            try:
                has_container = pub.has_container
            except Exception as exc:
                _log.warning(
                    f"Could not determine container status for publication "
                    f"'{pub.short_url}' (id {pub.id}), reason: {exc}. "
                    f"Assuming the container is missing.")
                has_container = False

            if has_container:
                num_with += 1
            else:
                num_without += 1

            #
            # Corrected policy (matches this command's docstring):
            #  - has a container AND a DOI  -> skip (immutable, must not change)
            #  - missing its container      -> (re)create it, even if it has a DOI
            #  - otherwise (container, no DOI) -> renew
            #  - asked to add open-format copies, container lacks them and
            #    they all exist       -> rebuild, even with a DOI
            #
            # When asked to add open-format copies, a publication with a
            # measurement whose copy is missing or out of date is left alone
            # whatever its DOI and container, as the option promises: a
            # container built now would lack that copy.
            #
            if (
                options['add_open_format_copies']
                and not self._open_format_copies_ready(pub)
            ):
                num_skipped += 1
                continue
            if (
                has_container
                and pub.has_doi
                and options['add_open_format_copies']
                and self._container_lacks_netcdf_copies(pub)
            ):
                self.stdout.write(
                    f"Adding NetCDF copies to the container of publication "
                    f"'{pub.short_url}'.")
            elif has_container and pub.has_doi:
                num_skipped += 1
                self.stdout.write(self.style.NOTICE(
                    f"Skipping publication '{pub.short_url}', because it already has a "
                    f"DOI and a container and should not change."))
                continue

            _log.info(f"Renewing container for publication '{pub.short_url}', id {pub.id}, {pub_idx+1}/{num_total}..")
            if not options['dry_run']:
                try:
                    pub.renew_container()
                    num_success += 1
                except Exception as exc:
                    _log.warning(f"Cannot container for publication {pub.id}, reason: {exc}")
                    num_failed += 1

        self.stdout.write(self.style.SUCCESS(
            f"Statistics before run: #with: {num_with}, #without: {num_without}"))
        self.stdout.write(self.style.SUCCESS(
            f"Statistics after run: #ok: {num_success}, #failed: {num_failed}, #skipped: {num_skipped}"))

        if options['dry_run']:
            self.stdout.write(self.style.WARNING("This was a dry run, nothing has been changed."))
        else:
            self.stdout.write(self.style.SUCCESS("Done."))
