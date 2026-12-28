"""Turning a built app image into catalogue rows.

``adownload_logo`` used to live here (and, verbatim, in ``bridge/mutations/repo.py``).
It fetched a manifest's logo mid-write and handed the file to ``release.logo.save()`` --
but ``Release.logo`` is a ForeignKey to ``MediaStore``, not a FileField, and is None for
a release being created, so every manifest carrying a logo raised and was swallowed into
a bare ``DBError``. The upstream URL now goes to ``Release.original_logo``; ingesting the
image into the datalayer is a separate piece of work.

Everything here is synchronous on purpose. ``transaction.atomic`` has no async form, and
the ``a``-prefixed ORM calls these used to make would each have run outside it. The two
async resolvers that need this (``scan_repo`` and ``create_app_image``) wrap it in
``sync_to_async``. Nothing below does IO other than the database -- the manifest has
already been fetched by the caller -- so there is nothing to be gained by staying async.
"""

from django.db import transaction
from koherent.utils import get_or_create_task

from bridge import models

from . import bloks
from .errors import DBError
from .fetch import RepoContents
from .models import (
    AppImageInputModel,
    KabinetConfigFile,
    ReleaseDescriptorModel,
    RepoBlokModel,
)


def upsert_app_image(
    app_image: AppImageInputModel,
    organization: models.Organization,
    repo: models.Repo | None = None,
) -> models.Flavour:
    """Create or update every row one built app image implies, and return its flavour.

    This is the unit of work behind both entry points into the catalogue: scanning a
    GitHub repo walks a ``kabinet.yml`` and calls this once per app image, and
    ``createAppImage`` calls it once for an image that was pushed directly. It used to
    exist only as the body of ``parse_config``'s loop, which is why ``createAppImage``
    shipped as a stub -- the work it needed was there but not reachable.

    ``repo`` is optional: an image registered through ``createAppImage`` has no source
    repository, which is what makes ``Flavour.repo`` nullable.
    """
    manifest = app_image.manifest
    # What a workflow creates here says so (`created_through`); an upsert that finds a row leaves it.
    task = get_or_create_task()

    app, _ = models.App.objects.get_or_create(
        identifier=manifest.identifier,
        organization=organization,
        defaults=dict(created_through=task),
    )

    release_fields: dict[str, object] = dict(
        scopes=manifest.scopes,
        # `Release.logo` is a FK to MediaStore, not a FileField. This used to call
        # `release.logo.save(...)` on that FK -- which is None for a new release --
        # so every manifest carrying a logo raised `AttributeError`, was wrapped into
        # a bare `DBError` and failed the whole scan. Until the image is ingested
        # into the datalayer, the upstream URL is what we have, and `original_logo`
        # is the field that holds it.
        original_logo=manifest.logo,
        entrypoint=manifest.entrypoint or "app",
    )
    release, _ = models.Release.objects.update_or_create(
        version=manifest.version,
        app=app,
        defaults=release_fields,
        create_defaults={**release_fields, "created_through": task},
    )

    image, _ = models.DockerImage.objects.update_or_create(
        image_string=app_image.image.image_string,
        organization=organization,
        defaults=dict(build_at=app_image.image.build_at),
    )

    flavour_fields: dict[str, object] = dict(
        deployment_id=app_image.app_image_id,
        flavour=app_image.app_image_id,
        selectors=[selector.model_dump() for selector in app_image.selectors],
        capabilities=None
        if app_image.capabilities is None
        else [
            capability.model_dump(exclude_none=True)
            for capability in app_image.capabilities
        ],
        repo=repo,
        image=image,
        manifest=manifest.model_dump(),
        requirements=[
            requirement.model_dump()
            for requirement in app_image.inspection.requirements
        ],
        bloks=[blok.model_dump(mode="json") for blok in app_image.inspection.bloks],
        blok_renders=bloks.render_bloks(
            blok.model_dump(mode="json") for blok in app_image.inspection.bloks
        ),
        action_logos=bloks.action_logos(
            (implementation.definition.unique_hash, implementation.logo)
            for implementation in app_image.inspection.implementations
        ),
        inspection=app_image.inspection.model_dump(mode="json"),
    )
    flavour, _ = models.Flavour.objects.update_or_create(
        release=release,
        name=app_image.flavour_name or "vanilla",
        defaults=flavour_fields,
        create_defaults={**flavour_fields, "created_through": task},
    )

    for implementation in app_image.inspection.implementations:
        definition = implementation.definition
        definition_fields: dict[str, object] = dict(
            description=definition.description or "",
            args=[port.model_dump() for port in definition.args],
            returns=[port.model_dump() for port in definition.returns],
            kind=definition.kind.value
            if hasattr(definition.kind, "value")
            else definition.kind,
            pure=definition.pure,
            idempotent=definition.idempotent,
            name=definition.name,
        )
        def_model, _ = models.Definition.objects.update_or_create(
            hash=definition.unique_hash,
            organization=organization,
            defaults=definition_fields,
            create_defaults={**definition_fields, "created_through": task},
        )
        def_model.flavours.add(flavour)
        store_collections(def_model, definition.collections, organization)

    return flavour


def store_collections(
    definition: models.Definition,
    names: list[str],
    organization: models.Organization,
) -> None:
    """Put ``definition`` in the collections its declaration names, as rekuest's registration
    does for an action (takt, ``upsert_implementation``): by ``(organization, name)``, created
    when missing. A definition is one row for every flavour that provides it, and its hash is its
    contract alone: like its name, its collections are those of the flavour imported last."""
    definition.collections.set(
        [
            models.Collection.objects.get_or_create(
                name=name, organization=organization, defaults={"description": ""}
            )[0]
            for name in dict.fromkeys(names)
        ]
    )


@transaction.atomic
def parse_config(
    config: KabinetConfigFile,
    repo: models.GithubRepo,
    organization: models.Organization,
) -> list[models.Flavour]:
    """Create or update every flavour a repo's ``kabinet.yml`` describes.

    Atomic, which it was not. A repo describing five app images used to write them one
    autocommitted row at a time, so a failure on the third left the first two committed
    and the organization holding a half-scanned catalogue that no later scan would
    reconcile -- there was no ``atomic`` anywhere in the codebase and ``ATOMIC_REQUESTS``
    is off.

    Failures still surface as ``DBError``, but the message now names the repo and carries
    the underlying error. It used to be the bare string "Could not create models from
    deployments" for any failure across six models, which told a caller nothing -- and
    every call site caught ``KeyError``, an exception this has never raised.
    """
    try:
        return [
            upsert_app_image(app_image, organization, repo=repo)
            for app_image in config.app_images
        ]
    except Exception as e:
        raise DBError(
            f"Could not create models from the app images of {repo}: {e}"
        ) from e


@transaction.atomic
def apply_release(
    descriptor: ReleaseDescriptorModel,
    repo: models.OciRepo,
    organization: models.Organization,
) -> models.Release:
    """Write the release a descriptor describes, as coming from the repository it was read in.

    An app belongs to the repository that first provided it. Importing is the user's act of
    trust in a registry namespace, so a second repository cannot publish under an identifier
    the first one holds: it is refused here, whatever its descriptor claims.

    A channel has one release at a time. Writing its next build removes the previous one,
    unless something was deployed from it: a running deployment keeps its release.
    """
    manifest = descriptor.manifest
    if not descriptor.flavours:
        raise DBError(
            f"The release {manifest.identifier} {manifest.version} in {repo} has no flavour."
        )

    app, _ = models.App.objects.select_for_update().get_or_create(
        identifier=manifest.identifier,
        organization=organization,
        defaults=dict(created_through=get_or_create_task()),
    )
    if app.source_id is None:
        app.source = repo
        app.save(update_fields=["source"])
    elif app.source_id != repo.pk:
        raise DBError(
            f"The app '{manifest.identifier}' comes from {app.source}; {repo} cannot publish releases of it."
        )

    for flavour in descriptor.flavours:
        release = upsert_app_image(
            flavour.to_app_image(manifest), organization, repo=repo
        ).release

    release.channel = descriptor.channel
    release.revision = descriptor.revision
    release.save(update_fields=["channel", "revision"])

    if descriptor.channel is not None:
        superseded = models.Release.objects.filter(
            app=app, channel=descriptor.channel
        ).exclude(pk=release.pk)
        superseded.exclude(flavours__deployments__isnull=False).delete()

    return release


@transaction.atomic
def apply_bloks(
    published: list[RepoBlokModel],
    repo: models.GithubRepo,
    organization: models.Organization,
) -> list[models.RepoBlok]:
    """Write the bloks a repository's ``bloks.yaml`` publishes: by key, and only those.

    A blok whose BSX does not parse is still written, with its ``parse_error``: one broken
    blok is the blok's problem, not the scan's. A key the file no longer lists is deleted;
    what rekuest installed from it stays there.
    """
    try:
        written = []
        for blok in published:
            declared = blok.declaration
            dependencies = [
                dependency.model_dump(mode="json")
                for dependency in declared.dependencies
            ]
            render = bloks.render_blok(
                {
                    "source": blok.source,
                    "context": declared.context.value,
                    **declared.declared(),
                }
            )
            row, _ = models.RepoBlok.objects.update_or_create(
                repo=repo,
                key=declared.key,
                defaults=dict(
                    organization=organization,
                    name=declared.name,
                    description=declared.description,
                    context=declared.context.value,
                    source=blok.source,
                    source_path=declared.source,
                    **declared.declared(),
                    dependencies=dependencies,
                    for_model=declared.for_model,
                    for_node=declared.for_node,
                    component_tree=render["component_tree"],
                    hash=render["hash"],
                    parse_error=render["parse_error"],
                ),
            )
            written.append(row)
        models.RepoBlok.objects.filter(repo=repo).exclude(
            key__in=[blok.declaration.key for blok in published]
        ).delete()
        return written
    except Exception as e:
        raise DBError(f"Could not write the bloks of {repo}: {e}") from e


def apply_contents(
    contents: RepoContents, repo: models.GithubRepo, organization: models.Organization
) -> None:
    """Write what a scan of ``repo`` found (``fetch.RepoContents``). A file it does not publish leaves its rows alone, except bloks: no bloks file, no bloks."""
    with transaction.atomic():
        if contents.config is not None:
            parse_config(contents.config, repo, organization)
        apply_bloks(contents.bloks or [], repo, organization)
