from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model

from django_versioned_models import services
from django_versioned_models.mixins import DataStatus, VersionedModel
from django_versioned_models.models import Release
from django_versioned_models.services import (
    approve_release,
    count_inactive_rows,
    count_release_rows,
    create_release,
    delete_inactive_rows,
    delete_release,
    deploy_release,
    deprecate_release,
    get_child_release_versions,
    get_versioned_models,
    get_versioned_models_ordered,
    lock_release,
    rename_release,
    unlock_release,
)
from tests.testapp.models import Category, CategoryNote, Part, PartSpec, Product, Supplier, Tag


@pytest.mark.django_db
class TestGetVersionedModels:
    def test_returns_concrete_versioned_subclasses(self) -> None:
        models = get_versioned_models()
        assert Category in models, "Category must be discovered"
        assert Product in models, "Product must be discovered"

    def test_excludes_abstract_base(self) -> None:
        models = get_versioned_models()
        assert VersionedModel not in models, "Abstract VersionedModel base must not appear"

    def test_excludes_non_versioned_models(self) -> None:
        models = get_versioned_models()
        assert Release not in models, "Release is not a VersionedModel — must not appear"


@pytest.mark.django_db
class TestGetVersionedModelsOrdered:
    def test_parent_comes_before_child(self) -> None:
        ordered = get_versioned_models_ordered()
        cat_idx = ordered.index(Category)
        prod_idx = ordered.index(Product)
        assert cat_idx < prod_idx, "Category (parent) must come before Product (child with FK)"

    def test_all_models_included(self) -> None:
        ordered = get_versioned_models_ordered()
        assert Category in ordered, "Category must be in ordered list"
        assert Product in ordered, "Product must be in ordered list"


@pytest.mark.django_db
class TestCreateRelease:
    def test_raises_when_source_release_does_not_exist(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            create_release(version="v2.0.0", based_on_version="nonexistent")

    def test_raises_when_source_release_is_not_locked(self, release: Release) -> None:
        with pytest.raises(ValueError, match="not locked"):
            create_release(version="v2.0.0", based_on_version=release.version)

    def test_new_release_is_unlocked(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        assert new.is_locked is False, "Newly branched release must be unlocked"

    def test_new_release_has_correct_based_on(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        assert new.based_on == locked_release_with_data, "based_on must point to source release"

    def test_new_release_stores_description(self, locked_release_with_data: Release) -> None:
        new = create_release(
            version="v3.0.0",
            based_on_version=locked_release_with_data.version,
            description="Patch release",
        )
        assert new.description == "Patch release", "description must be stored"

    def test_new_release_stores_user_id(self, locked_release_with_data: Release, db: None) -> None:
        user_model = get_user_model()
        user = user_model.objects.create_user(username="ci_bot", password="x")
        new = create_release(
            version="v3.0.0",
            based_on_version=locked_release_with_data.version,
            user_id=user.pk,
        )
        assert new.created_by_id == user.pk, "user_id must be stored as created_by_id"

    def test_copies_active_rows(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        source_active = Category.objects.all_rows(locked_release_with_data).filter(active=True).count()
        copied_active = Category.objects.all_rows(new).filter(active=True).count()
        assert copied_active == source_active, "All active rows must be copied"

    def test_copies_inactive_rows(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        source_inactive = Category.objects.all_rows(locked_release_with_data).filter(active=False).count()
        copied_inactive = Category.objects.all_rows(new).filter(active=False).count()
        assert copied_inactive == source_inactive, "Inactive rows must also be copied"

    def test_copies_all_row_count(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        source_count = Category.objects.all_rows(locked_release_with_data).count()
        new_count = Category.objects.all_rows(new).count()
        assert new_count == source_count, "Total row count must match after copy"

    def test_remaps_fk_relationships(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        new_products = Product.objects.all_rows(new).select_related("category")
        new_category_ids = set(Category.objects.all_rows(new).values_list("pk", flat=True))
        for product in new_products:
            if product.category_id is not None:
                assert (
                    product.category_id in new_category_ids
                ), f"Product '{product.name}' FK must point to new release's category, not source"

    def test_preserves_row_status(self, locked_release_with_data: Release) -> None:
        new = create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)
        source_approved = Category.objects.all_rows(locked_release_with_data).filter(status=DataStatus.APPROVED).count()
        new_approved = Category.objects.all_rows(new).filter(status=DataStatus.APPROVED).count()
        assert new_approved == source_approved, "Row statuses must be preserved in the copy"

    def test_is_atomic_rolls_back_on_error(self, locked_release_with_data: Release) -> None:
        release_count_before = Release.objects.count()
        with patch(
            "django_versioned_models.services._copy_model_rows",
            side_effect=RuntimeError("forced failure"),
        ):
            with pytest.raises(RuntimeError, match="forced failure"):
                create_release(version="v3.0.0", based_on_version=locked_release_with_data.version)

        assert (
            Release.objects.count() == release_count_before
        ), "Transaction must roll back — no new release must be persisted on error"


@pytest.mark.django_db
class TestCreateReleaseNonVersionedForeignKey:
    def test_create_release_keeps_fk_to_non_versioned_model(self, release: Release, supplier: Supplier) -> None:
        Part.objects.create(name="Bolt", release=release, supplier=supplier)
        release.lock()
        new = create_release("v2.0.0", release.version)
        assert Part.objects.get(release=new).supplier_id == supplier.pk, "FK to a shared model must be kept"
        assert Supplier.objects.count() == 1, "Non-versioned rows must not be duplicated"


@pytest.mark.django_db
class TestLockRelease:
    def test_lock_release_succeeds(self, release: Release) -> None:
        locked = lock_release(release.version)
        locked.refresh_from_db()
        assert locked.is_locked is True, "lock_release() must lock the release"

    def test_lock_release_sets_locked_at(self, release: Release) -> None:
        locked = lock_release(release.version)
        locked.refresh_from_db()
        assert locked.locked_at is not None, "locked_at must be set by lock_release()"

    def test_lock_release_not_found_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            lock_release("nonexistent-version")

    def test_lock_release_already_locked_raises(self, locked_release: Release) -> None:
        with pytest.raises(ValueError, match="already locked"):
            lock_release(locked_release.version)


class TestRenameRelease:
    def test_rename_release_valid_name_updates_version(self, release: Release) -> None:
        renamed = rename_release(release.version, "v1.0.0-final")
        release.refresh_from_db()
        assert release.version == "v1.0.0-final", f"Expected renamed version, got {release.version}"
        assert renamed.pk == release.pk, "rename must update the same row, not create a new one"

    def test_rename_release_with_rows_keeps_rows_attached(self, release: Release, product: Product) -> None:
        rename_release(release.version, "v-renamed")
        product.refresh_from_db()
        assert product.release.version == "v-renamed", "Rows must follow the renamed release"

    def test_rename_release_locked_release_succeeds(self, locked_release: Release) -> None:
        rename_release(locked_release.version, "v-locked-renamed")
        locked_release.refresh_from_db()
        assert locked_release.version == "v-locked-renamed", "Locked (not deployed) release must be renamable"
        assert locked_release.is_locked is True, "Rename must not change lock state"

    def test_rename_release_strips_whitespace(self, release: Release) -> None:
        rename_release(release.version, "  v2  ")
        release.refresh_from_db()
        assert release.version == "v2", f"Expected stripped name, got {release.version!r}"

    def test_rename_release_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            rename_release("ghost", "v9")

    def test_rename_release_deployed_release_raises(self, locked_release: Release) -> None:
        locked_release.deploy()
        with pytest.raises(ValueError, match="deployed"):
            rename_release(locked_release.version, "v-new")

    def test_rename_release_existing_name_raises(self, release: Release, locked_release: Release) -> None:
        with pytest.raises(ValueError, match="already exists"):
            rename_release(release.version, locked_release.version)

    def test_rename_release_same_name_raises(self, release: Release) -> None:
        with pytest.raises(ValueError, match="already named"):
            rename_release(release.version, release.version)

    @pytest.mark.parametrize("new_version", ["", "   "])
    def test_rename_release_empty_name_raises(self, release: Release, new_version: str) -> None:
        with pytest.raises(ValueError, match="must not be empty"):
            rename_release(release.version, new_version)

    def test_rename_release_too_long_name_raises(self, release: Release) -> None:
        with pytest.raises(ValueError, match="at most 50 characters"):
            rename_release(release.version, "v" * 51)


@pytest.mark.django_db
class TestDeleteRelease:
    def test_delete_release_draft_release_removes_release_and_rows(self, release: Release, product: Product) -> None:
        deleted = delete_release(release.version)
        assert not Release.objects.filter(version=release.version).exists(), "Release must be deleted"
        assert Category.objects.filter(release_id=release.pk).count() == 0, "Category rows must be deleted"
        assert Product.objects.filter(release_id=release.pk).count() == 0, "Product rows must be deleted"
        assert deleted == {
            "testapp.Product": 1,
            "testapp.Category": 1,
            "django_versioned_models.Release": 1,
        }, f"Unexpected deletion counts: {deleted}"

    def test_delete_release_locked_release_removes_all_rows(self, locked_release_with_data: Release) -> None:
        release_pk = locked_release_with_data.pk
        deleted = delete_release(locked_release_with_data.version)
        assert not Release.objects.filter(pk=release_pk).exists(), "Locked release must be deletable"
        assert Category.objects.filter(release_id=release_pk).count() == 0, "Inactive rows must be deleted too"
        assert deleted["testapp.Category"] == 2, f"Expected 2 categories deleted, got {deleted}"
        assert deleted["testapp.Product"] == 2, f"Expected 2 products deleted, got {deleted}"

    def test_delete_release_leaves_other_releases_untouched(self, release: Release, category: Category) -> None:
        other = Release.objects.create(version="v-other")
        Category.objects.create(name="Keep me", release=other)
        delete_release(release.version)
        assert Category.objects.all_rows(other).count() == 1, "Rows of other releases must survive"

    def test_delete_release_dry_run_deletes_nothing(self, release: Release, product: Product) -> None:
        planned = delete_release(release.version, dry_run=True)
        assert Release.objects.filter(pk=release.pk).exists(), "Dry run must not delete the release"
        assert Product.objects.filter(pk=product.pk).exists(), "Dry run must not delete rows"
        assert planned == {
            "testapp.Category": 1,
            "testapp.Product": 1,
            "django_versioned_models.Release": 1,
        }, f"Unexpected dry-run counts: {planned}"

    def test_delete_release_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            delete_release("ghost")

    @pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry_run"])
    def test_delete_release_deployed_release_raises(self, locked_release_with_data: Release, dry_run: bool) -> None:
        locked_release_with_data.deploy()
        with pytest.raises(ValueError, match="deployed and cannot be deleted"):
            delete_release(locked_release_with_data.version, dry_run=dry_run)
        assert Release.objects.filter(pk=locked_release_with_data.pk).exists(), "Deployed release must survive"
        assert Category.objects.all_rows(locked_release_with_data).count() == 2, "Deployed rows must survive"

    def test_delete_release_with_child_release_keeps_child_and_clears_based_on(
        self, locked_release_with_data: Release
    ) -> None:
        child = create_release("v3.0.0", based_on_version=locked_release_with_data.version)
        delete_release(locked_release_with_data.version)
        child.refresh_from_db()
        assert child.based_on is None, "Child release must lose its based_on link"
        assert Category.objects.all_rows(child).count() == 2, "Child release rows must survive"

    def test_get_child_release_versions_lists_direct_branches(self, locked_release_with_data: Release) -> None:
        create_release("v3.1.0", based_on_version=locked_release_with_data.version)
        create_release("v3.0.0", based_on_version=locked_release_with_data.version)
        children = get_child_release_versions(locked_release_with_data.version)
        assert children == ["v3.0.0", "v3.1.0"], f"Unexpected children: {children}"

    def test_delete_release_protected_rows_raises_and_rolls_back(self, release: Release, product: Product) -> None:
        CategoryNote.objects.create(category=product.category, text="pinned")
        with pytest.raises(ValueError, match="still referenced by testapp.CategoryNote"):
            delete_release(release.version)
        assert Release.objects.filter(pk=release.pk).exists(), "Release must survive a blocked delete"
        assert Product.objects.filter(pk=product.pk).exists(), "Rows deleted before the block must be rolled back"


@pytest.mark.django_db
class TestCountReleaseRows:
    def test_count_release_rows_includes_inactive_rows(self, locked_release_with_data: Release) -> None:
        counts = count_release_rows(locked_release_with_data)
        assert counts == {"testapp.Category": 2, "testapp.Product": 2}, f"Unexpected counts: {counts}"

    def test_count_release_rows_empty_release_is_empty(self, release: Release) -> None:
        assert not count_release_rows(release), "A release with no rows must report no counts"


@pytest.mark.django_db
class TestApproveReleaseService:
    def test_approve_release_approves_active_draft_rows_and_reports_counts(self, release: Release) -> None:
        Category.objects.create(name="A", release=release)
        Category.objects.create(name="B", release=release).deactivate()
        future = Category.objects.create(name="C", release=release)
        future.mark_future_development()
        assert approve_release(release.version) == {"testapp.Category": 1}, "Only active DRAFT rows are approved"
        assert Category.objects.get(pk=future.pk).status == DataStatus.FUTURE_DEVELOPMENT, "Future rows untouched"

    def test_approve_release_nothing_to_approve_returns_empty(self, release: Release) -> None:
        assert not approve_release(release.version), "No DRAFT rows means no counts"

    @pytest.mark.parametrize("deploy", [False, True], ids=["locked", "deployed"])
    def test_approve_release_frozen_release_raises(self, locked_release: Release, deploy: bool) -> None:
        if deploy:
            locked_release.deploy()
        with pytest.raises(ValueError, match="approve rows before locking"):
            approve_release(locked_release.version)

    def test_approve_release_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            approve_release("ghost")


@pytest.mark.django_db
class TestUnlockReleaseService:
    def test_unlock_release_unlocks_and_clears_locked_at(self, locked_release: Release) -> None:
        unlock_release(locked_release.version)
        locked_release.refresh_from_db()
        assert (locked_release.is_locked, locked_release.locked_at) == (False, None), "Release must be unlocked"

    def test_unlock_release_dry_run_changes_nothing(self, locked_release: Release) -> None:
        unlock_release(locked_release.version, dry_run=True)
        assert Release.objects.get(pk=locked_release.pk).is_locked is True, "Dry run must not unlock"

    @pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry_run"])
    def test_unlock_release_deployed_raises(self, deployed_release: Release, dry_run: bool) -> None:
        with pytest.raises(ValueError, match="deployed to production"):
            unlock_release(deployed_release.version, dry_run=dry_run)

    def test_unlock_release_not_locked_raises(self, release: Release) -> None:
        with pytest.raises(ValueError, match="not locked"):
            unlock_release(release.version)

    def test_unlock_release_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            unlock_release("ghost")


@pytest.mark.django_db
class TestDeployReleaseService:
    def test_deploy_release_marks_deployed(self, locked_release: Release) -> None:
        deploy_release(locked_release.version)
        locked_release.refresh_from_db()
        assert locked_release.deployed is True and locked_release.deployed_at is not None, "Must be deployed"

    def test_deploy_release_unlocked_raises(self, release: Release) -> None:
        with pytest.raises(ValueError, match="must be locked"):
            deploy_release(release.version)

    def test_deploy_release_already_deployed_raises(self, deployed_release: Release) -> None:
        with pytest.raises(ValueError, match="already deployed"):
            deploy_release(deployed_release.version)

    def test_deploy_release_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            deploy_release("ghost")


@pytest.mark.django_db
class TestDeprecateReleaseService:
    def test_deprecate_release_then_undo(self, release: Release) -> None:
        deprecate_release(release.version)
        assert Release.objects.get(pk=release.pk).is_deprecated is True, "Release must be deprecated"
        deprecate_release(release.version, undo=True)
        assert Release.objects.get(pk=release.pk).is_deprecated is False, "Undo must restore the release"

    def test_deprecate_release_deployed_release_succeeds(self, deployed_release: Release) -> None:
        deprecate_release(deployed_release.version)
        assert Release.objects.get(pk=deployed_release.pk).is_deprecated is True, "Deployed can be deprecated"

    def test_deprecate_release_already_deprecated_raises(self, release: Release) -> None:
        deprecate_release(release.version)
        with pytest.raises(ValueError, match="already deprecated"):
            deprecate_release(release.version)

    def test_deprecate_release_undo_not_deprecated_raises(self, release: Release) -> None:
        with pytest.raises(ValueError, match="not deprecated"):
            deprecate_release(release.version, undo=True)

    def test_deprecate_release_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            deprecate_release("ghost")


@pytest.mark.django_db
class TestCreateReleaseValidation:
    def test_create_release_standalone_creates_unlocked_release(self, db: None) -> None:
        release = create_release("v9.0.0")
        assert (release.is_locked, release.based_on) == (False, None), "Standalone release must be empty and unlocked"

    def test_create_release_strips_whitespace(self, db: None) -> None:
        assert create_release("  v9.0.0  ").version == "v9.0.0", "Version must be stripped"

    @pytest.mark.parametrize("version", ["", "   "])
    def test_create_release_empty_name_raises(self, db: None, version: str) -> None:
        with pytest.raises(ValueError, match="must not be empty"):
            create_release(version)
        assert not Release.objects.exists(), "Nothing must be created"

    def test_create_release_too_long_name_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="at most 50 characters"):
            create_release("x" * 51)

    def test_create_release_existing_name_standalone_raises(self, release: Release) -> None:
        with pytest.raises(ValueError, match="already exists"):
            create_release(release.version)

    def test_create_release_existing_name_branch_raises_and_copies_nothing(
        self, release: Release, locked_release_with_data: Release
    ) -> None:
        rows_before = Category.objects.count()
        with pytest.raises(ValueError, match="already exists"):
            create_release(release.version, locked_release_with_data.version)
        assert Category.objects.count() == rows_before, "A refused branch must not copy rows"

    def test_create_release_concurrent_duplicate_insert_raises_value_error(
        self, locked_release_with_data: Release, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Simulate losing the race: the name was free at check time, taken by the time of the insert.
        monkeypatch.setattr(services, "_clean_new_version", lambda version, label: version)
        Release.objects.create(version="v-race")
        with pytest.raises(ValueError, match="already exists"):
            create_release("v-race", locked_release_with_data.version)

    def test_rename_release_concurrent_duplicate_raises_value_error(
        self, release: Release, locked_release: Release, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(services, "_clean_new_version", lambda version, label: version)
        with pytest.raises(ValueError, match="already exists"):
            rename_release(release.version, locked_release.version)


@pytest.fixture(name="inactive_category")
def fixture_inactive_category(release: Release) -> Category:
    cat = Category.objects.create(name="Old", release=release)
    cat.deactivate()
    return cat


@pytest.mark.django_db
class TestDeleteInactiveRows:
    def test_delete_inactive_rows_removes_only_inactive_rows(
        self, release: Release, product: Product, inactive_category: Category
    ) -> None:
        deleted = delete_inactive_rows(release.version)
        assert deleted == {"testapp.Category": 1}, f"Unexpected deleted counts: {deleted}"
        assert not Category.objects.filter(pk=inactive_category.pk).exists(), "Inactive row must be deleted"
        assert Product.objects.filter(pk=product.pk).exists(), "Active rows must be kept"
        assert Category.objects.filter(pk=product.category_id).exists(), "Active rows must be kept"

    def test_delete_inactive_rows_leaves_other_releases_untouched(
        self, inactive_category: Category, other_release: Release
    ) -> None:
        other = Category.objects.create(name="Other old", release=other_release)
        other.deactivate()
        delete_inactive_rows(inactive_category.release.version)
        assert Category.objects.filter(pk=other.pk).exists(), "Inactive rows of other releases must be kept"

    def test_delete_inactive_rows_dry_run_deletes_nothing(self, inactive_category: Category) -> None:
        planned = delete_inactive_rows(inactive_category.release.version, dry_run=True)
        assert planned == {"testapp.Category": 1}, f"Unexpected planned counts: {planned}"
        assert Category.objects.filter(pk=inactive_category.pk).exists(), "Dry run must delete nothing"

    def test_delete_inactive_rows_no_inactive_rows_returns_empty(self, release: Release, product: Product) -> None:
        assert not delete_inactive_rows(release.version), "Nothing to delete must return no counts"

    def test_delete_inactive_rows_removes_m2m_links_of_deleted_rows(self, tagged_part: Part) -> None:
        tagged_part.deactivate()
        deleted = delete_inactive_rows(tagged_part.release.version)
        assert deleted["testapp.Part"] == 1, f"Inactive part must be deleted: {deleted}"
        assert Tag.objects.filter(release=tagged_part.release).count() == 2, "Active tags must be kept"

    def test_delete_inactive_rows_missing_release_raises(self, db: None) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            delete_inactive_rows("ghost")

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_delete_inactive_rows_locked_release_raises(self, locked_release_with_data: Release, dry_run: bool) -> None:
        with pytest.raises(ValueError, match="is locked"):
            delete_inactive_rows(locked_release_with_data.version, dry_run=dry_run)
        counts = count_inactive_rows(locked_release_with_data)
        assert counts == {"testapp.Category": 1}, f"Locked release rows must be kept: {counts}"

    def test_delete_inactive_rows_deployed_release_raises(self, locked_release_with_data: Release) -> None:
        locked_release_with_data.deploy()
        with pytest.raises(ValueError, match="is locked"):
            delete_inactive_rows(locked_release_with_data.version)

    def test_delete_inactive_rows_active_fk_to_inactive_row_raises(self, release: Release, product: Product) -> None:
        product.category.deactivate()
        with pytest.raises(ValueError, match="testapp.Product.category"):
            delete_inactive_rows(release.version)
        product.refresh_from_db()
        assert product.category_id is not None, "Active row must keep its reference"

    def test_delete_inactive_rows_active_cascade_child_raises(self, release: Release) -> None:
        part = Part.objects.create(name="Bolt", release=release)
        spec = PartSpec.objects.create(part=part, release=release)
        part.deactivate()
        with pytest.raises(ValueError, match="testapp.PartSpec.part"):
            delete_inactive_rows(release.version)
        assert PartSpec.objects.filter(pk=spec.pk).exists(), "Active CASCADE child must not be deleted"

    def test_delete_inactive_rows_active_m2m_to_inactive_row_raises(self, tagged_part: Part) -> None:
        tagged_part.tags.first().deactivate()
        with pytest.raises(ValueError, match="testapp.Part.tags"):
            delete_inactive_rows(tagged_part.release.version)
        assert tagged_part.tags.count() == 2, "Active row must keep its many-to-many links"

    def test_delete_inactive_rows_protected_rows_raises_and_rolls_back(
        self, release: Release, inactive_category: Category
    ) -> None:
        old_part = Part.objects.create(name="Old part", release=release)
        old_part.deactivate()
        CategoryNote.objects.create(category=inactive_category, text="pinned")
        with pytest.raises(ValueError, match="still referenced by testapp.CategoryNote"):
            delete_inactive_rows(release.version)
        assert Category.objects.filter(pk=inactive_category.pk).exists(), "Protected row must survive"
        assert Part.objects.filter(pk=old_part.pk).exists(), "Rows deleted before the block must be rolled back"
