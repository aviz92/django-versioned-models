"""
Management command: delete_inactive_rows

Permanently delete every inactive (soft-deleted) row of a release.
Only allowed while the release is neither locked nor deployed, and refused while an
active row of the release still points to an inactive one.

Usage:
    python manage.py delete_inactive_rows --release-version v1.2.0
    python manage.py delete_inactive_rows --release-version v1.2.0 --dry-run
    python manage.py delete_inactive_rows --release-version v1.2.0 --force
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from django_versioned_models.services import delete_inactive_rows


class Command(BaseCommand):
    help = "Delete all inactive rows of a release (not allowed for locked or deployed releases)"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--release-version", required=True)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be deleted without deleting anything",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Skip confirmation prompt (for CI/automation — use with caution)",
        )

    def handle(self, **kwargs: Any) -> None:
        version = kwargs["release_version"]

        if not (planned := self._run(version, dry_run=True)):
            self.stdout.write(self.style.NOTICE(f"Release {version} has no inactive rows — nothing to delete."))
            return

        self.stdout.write(f"Release {version} — inactive rows to delete:\n{self._format_counts(planned)}")

        if kwargs["dry_run"]:
            self.stdout.write(self.style.NOTICE("Dry run — nothing was deleted."))
            return

        if not kwargs["force"]:
            self.stdout.write(
                self.style.WARNING(
                    f"\n⚠️  WARNING: You are about to permanently delete the inactive rows of release {version}.\n"
                    f"   This cannot be undone.\n"
                )
            )
            if input("Type the version name to confirm: ").strip() != version:  # noqa: S322
                raise CommandError("Confirmation failed. Aborting.")

        deleted = self._run(version, dry_run=False)
        summary = self._format_counts(deleted)
        self.stdout.write(self.style.SUCCESS(f"🗑️  Inactive rows of release {version} deleted. Removed:\n{summary}"))

    @staticmethod
    def _run(version: str, dry_run: bool) -> dict[str, int]:
        try:
            return delete_inactive_rows(version, dry_run=dry_run)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

    @staticmethod
    def _format_counts(counts: dict[str, int]) -> str:
        return "\n".join(f"   {label}: {count}" for label, count in counts.items())
