import datetime
import hashlib
import json
import re
from collections.abc import Callable, Iterable
from typing import Optional, TypeVar, cast

import strawberry
import strawberry.django
import strawberry_django
from arkitekt_service.collaborations.guests import guest_of, object_scope
from authentikate import models as auth_models
from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import Count, Model, Prefetch, Q, QuerySet
from django.db.models.fields.json import KeyTextTransform
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON
from strawberry_django.filters import apply as apply_filters
from strawberry_django.optimizer import optimize

from bridge import enums, filters, models, scalars, scoping, types
from bridge import filters as filters_module
from bridge.repo import bloks as repo_bloks
from bridge.repo import selectors
from embeddings import search
from embeddings.strawberry import Embedding, embedding_of
from rekuest_core import enums as rkenums
from rekuest_core import scalars as rkscalars
from rekuest_core.objects import models as rmodels
from rekuest_core.objects import types as rtypes

from .type_gen import create_stats_type


def stored_logo(store: models.MediaStore | None) -> str | None:
    """The path of an ingested logo, or None when none has been ingested.

    A logo lives in the datalayer as a ``MediaStore`` row, but the API has always declared
    it a ``String``. Its path is the string that identifies it; a client reads the bytes with
    a datalayer access grant, never a presigned URL.
    """
    return store.path if store is not None else None


DESCRIPTORS_DESCRIPTION = "This object's descriptors, a flat mapping of key to value: the facts about it that a trigger can test (e.g. `@kabinet/status`). The keys are the ones kabinet declares for this structure, and the values are the ones a signal about the object carries. Empty for a structure that declares none"


def resolve_descriptors(root: Model) -> JSON:
    """The descriptors of a hosted object, as they are stored on it (``kabinet_server.service``)."""
    from kabinet_server.service import service  # the declaration imports bridge.models

    return service.describe(root)


def build_prescoped_queryset(
    info: Info, queryset: QuerySet, field: str | None = None
) -> QuerySet:
    """Narrow ``queryset`` to the request's organization.

    Everything is always organization-scoped; there is no per-request scope override.
    When no explicit field is given, the path to the organization is auto-discovered
    (a direct ``organization`` FK, or one reached through required FKs) by
    :func:`bridge.scoping.organization_path`.

    Fails closed, which it did not. When ``organization_path`` found no path this
    produced ``queryset.filter(**{None: organization})`` -- a `TypeError` at best, and a
    silent tenancy hole in any Django version that tolerated it. The sibling
    :func:`bridge.scoping.for_org` has always raised here; the two mechanisms guarding
    the same boundary now agree.
    """
    field = field or scoping.organization_path(queryset.model)
    if field is None:
        raise LookupError(
            f"{queryset.model.__name__} has no path to an organization and is not registered in bridge.scoping.UNSCOPED_MODELS, so it cannot be scoped to the requesting organization."
        )
    # At a root field, a guest of the organization is held to what is in their collaborations.
    return object_scope(
        queryset.filter(**{field: info.context.request.organization}), info=info
    )


def build_prescoper(
    field: str | None = None,
) -> Callable[[QuerySet, Info], QuerySet]:
    def prescoper(queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field=field)

    return prescoper


@strawberry_django.type(
    auth_models.User, description="Represents an authenticated user."
)
class User:
    sub: strawberry.ID = strawberry_django.field(
        description="The subject identifier of the user."
    )


@strawberry_django.type(
    auth_models.Device,
    description="Represents a device assigned to users within an organization.",
)
class Device:
    id: strawberry.ID = strawberry_django.field(description="Unique ID of the device.")
    device_id: strawberry.ID = strawberry_django.field(
        description="The device identifier."
    )


@strawberry_django.type(
    auth_models.App,
    description="A client application registered with the authentication provider.",
)
class ClientApp:
    id: strawberry.ID = strawberry_django.field(description="Unique ID of the app.")
    identifier: str = strawberry_django.field(
        description="The unique identifier of the app."
    )


@strawberry_django.type(
    auth_models.Release, description="A released version of a client application."
)
class ClientRelease:
    id: strawberry.ID = strawberry_django.field(description="Unique ID of the release.")
    app: ClientApp = strawberry_django.field(
        description="The app this release belongs to."
    )
    version: str = strawberry_django.field(description="Version string of the release.")


def _client_name(root: auth_models.Client) -> str:
    """Its name, else its client id: authentikate allows a nameless client."""
    return str(root.name or root.client_id)


@strawberry_django.type(
    auth_models.Client,
    pagination=True,
    description="Represents a registered OAuth2 client.",
)
class Client:
    id: strawberry.ID = strawberry_django.field(description="Unique ID of the client.")
    name: str = strawberry_django.field(
        resolver=_client_name,
        only=["name", "client_id"],
        description="Name of the client.",
    )
    client_id: str = strawberry_django.field(description="OAuth2 client ID.")
    release: ClientRelease | None = strawberry_django.field(
        description="Release associated with the client."
    )
    device: Device | None = strawberry_django.field(
        description="Device associated with the client."
    )


@strawberry_django.type(
    auth_models.Organization, description="Represents an organization in the system."
)
class Organization:
    id: strawberry.ID = strawberry_django.field(
        description="This service's id of the organization."
    )
    identifier: str = strawberry_django.field(
        description="The organization across issuers and services: `<issuer>#<org>`."
    )


@strawberry_django.type(
    models.GithubRepo,
    description="A GitHub repository tracked by Kabinet and scanned for deployable Arkitekt apps.",
    filters=filters.GithubRepoFilter,
    ordering=filters.GithubRepoOrder,
    pagination=True,
)
class GithubRepo:
    id: auto
    name: str = strawberry_django.field(
        description="The human-readable name of the repository."
    )
    repo: str = strawberry_django.field(
        description="The repository name on GitHub (the part after the owner)."
    )
    branch: str = strawberry_django.field(
        description="The branch that is scanned for app manifests."
    )
    user: str = strawberry_django.field(
        description="The GitHub owner (user or organization) of the repository."
    )
    flavours: list["Flavour"] = strawberry_django.field(
        description="The flavours discovered by scanning this repository."
    )
    bloks: list["RepoBlok"] = strawberry_django.field(
        description="The bloks this repository publishes on its own, in its `.arkitekt/bloks.yaml`."
    )
    updated_at: datetime.datetime = strawberry_django.field(
        description="When this repository was last updated."
    )
    added_at: datetime.datetime = strawberry_django.field(
        description="When this repository was first added to Kabinet."
    )
    creator: User | None = strawberry_django.field(
        description="The member who added this repository, if known."
    )
    organization: Organization = strawberry_django.field(
        description="The organization that owns this repository."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors, description=DESCRIPTORS_DESCRIPTION
    )

    @strawberry_django.field(
        description="This repository's stored vector, as `<model id>:<floats>`. Null until it has been indexed."
    )
    def embedding(self) -> Embedding | None:
        return embedding_of(self)

    @strawberry_django.field(
        description="How many flavours scanning this repository found: a count, without listing them.",
        annotate={"_flavour_count": Count("flavours", distinct=True)},
    )
    def flavour_count(self) -> int:
        if hasattr(self, "_flavour_count"):
            return self._flavour_count
        return self.flavours.count()

    @strawberry_django.field(
        description="How many bloks this repository publishes on its own: a count, without listing them.",
        annotate={"_blok_count": Count("bloks", distinct=True)},
    )
    def blok_count(self) -> int:
        if hasattr(self, "_blok_count"):
            return self._blok_count
        return self.bloks.count()

    @strawberry_django.field(
        description="The URL for opening a new issue against this repository on GitHub."
    )
    def issue_url(self) -> str:
        return self.issue_url

    @strawberry_django.field(description="The URL of this repository on GitHub.")
    def url(self) -> str:
        return f"https://github.com/{self.user}/{self.repo}"

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="organization")


#: The keys whose value is any JSON (a descriptor's value, a local's default, a literal): kept as written.
LITERAL_KEYS = ("value", "default", "value_literal", "static_value")


def _camel(value: object) -> object:
    """``value`` with its keys in camelCase and its nulls left out: a GraphQL input of it.

    A descriptor's ``value``, a local's ``default`` and a literal are any JSON, so their keys stay as they are.
    """
    if isinstance(value, dict):
        return {
            re.sub(r"_([a-z0-9])", lambda m: m.group(1).upper(), key): item
            if key in LITERAL_KEYS
            else _camel(item)
            for key, item in value.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_camel(item) for item in value]
    return value


def _install_fields(blok: models.RepoBlok) -> dict:
    """The `CreateBlokInput` a repository blok is installed with, without its `originHash`.

    Only the input's own keys and its dependencies are camelCased: a demo is the blok's data,
    and its keys are what the blok reads. What it owns (locals, queries, subscriptions) is in
    its BSX.
    """
    fields = {
        "name": blok.name,
        "description": blok.description,
        "context": blok.context,
        "source": blok.source,
        "vocab": blok.vocab,
        "catalogs": blok.catalogs or None,
        "module": blok.module,
        # A demo is the blok's data: its keys are what the blok reads.
        "demo": blok.demo or None,
        "dependencies": _camel(blok.dependencies or []),
        "forModel": blok.for_model,
        "forNode": blok.for_node,
        "origin": blok.origin,
    }
    return {key: value for key, value in fields.items() if value is not None}


def _install_hash(fields: dict) -> str:
    """``sha256:`` of what installing writes: the same fields hash alike, any change hashes anew."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


@strawberry_django.type(
    models.RepoBlok,
    description=(
        "A blok a GitHub repository publishes on its own, in its `.arkitekt/bloks.yaml`. Read when its repository is scanned; nothing of it runs here. It is installed by copying it into rekuest as a custom blok (`installInput`), which keeps its `origin`."
    ),
    filters=filters.RepoBlokFilter,
    pagination=True,
)
class RepoBlok:
    id: auto
    key: str = strawberry_django.field(
        description="Unique in its repository: what a scan finds it again by."
    )
    name: str = strawberry_django.field(
        description="The name it is installed under in rekuest."
    )
    description: str | None = strawberry_django.field(
        description="What the repository says it shows."
    )
    source: str = strawberry_django.field(
        description="The blok as BSX, as the repository publishes it."
    )
    source_path: str | None = strawberry_django.field(
        description="The file of the repository its BSX was read from; null when it is written inline."
    )
    hash: str = strawberry_django.field(
        description="A SHA-256 of what the blok draws: its component tree, context and what it declares beside it. A client keeps its preview under it; whether an installed copy is out of date is `installHash`'s to say."
    )
    component_tree: JSON | None = strawberry_django.field(
        description="The whole component tree as one JSON value (a list of roots, snake_case keys). Null when the source does not parse."
    )
    vocab: int = strawberry_django.field(
        description="The blok language version it speaks; 2 is the only one."
    )
    catalogs: JSON = strawberry_django.field(
        description="The catalogs it needs, as name@version."
    )
    module: str | None = strawberry_django.field(
        description="The module (an app's own UI extras, registered in rekuest) it renders against besides its catalogs; the Orkestrator's when null."
    )
    demo: JSON = strawberry_django.field(
        description="What a preview renders it with, as a rekuest_core BlokDemoInput."
    )
    dependencies: JSON = strawberry_django.field(
        description="The agents it draws from, as rekuest_core AgentDependencyInputs (snake_case keys)."
    )
    for_model: str | None = strawberry_django.field(
        description="The model ('sha256:...') this blok decorates, if any."
    )
    for_node: str | None = strawberry_django.field(
        description="The node of `forModel` it attaches to; the model's root when null."
    )
    parse_error: str | None = strawberry_django.field(
        description="Why its BSX does not parse, or null."
    )
    repo: GithubRepo = strawberry_django.field(
        description="The repository that publishes it."
    )
    updated_at: datetime.datetime = strawberry_django.field(
        description="When a scan last wrote it."
    )
    added_at: datetime.datetime = strawberry_django.field(
        description="When a scan first found it."
    )

    @strawberry_django.field(
        description="What draws it, as its `<Blok context=...>` says: PANEL or SCENE.",
        only=["context"],
    )
    def context(self) -> rkenums.ComponentContext:
        return rkenums.ComponentContext(self.context)

    @strawberry_django.field(
        description="Where it comes from, as rekuest keeps it on an installed copy (`Blok.origin`): `github:<owner>/<repo>:<branch>#<key>`. The same whenever the repository is tracked again.",
        select_related=["repo"],
    )
    def origin(self) -> str:
        return self.origin

    @strawberry_django.field(
        description=(
            "A SHA-256 of everything installing it writes: its name, description, BSX, declarations (demo, catalogs, ...), dependencies and target. It is the `originHash` an installed copy keeps, so a copy whose `originHash` differs is out of date, whatever changed."
        ),
        select_related=["repo"],
    )
    def install_hash(self) -> str:
        return _install_hash(_install_fields(self))

    @strawberry_django.field(
        description="What installs it: rekuest's `CreateBlokInput`, camelCase, with its `origin` and `originHash` (= `installHash`). Sent to rekuest's `createBlok` as it is; sending it again updates the installed copy in place.",
        select_related=["repo"],
    )
    def install_input(self) -> JSON:
        fields = _install_fields(self)
        return {**fields, "originHash": _install_hash(fields)}

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="organization")


@strawberry_django.type(
    models.OciRepo,
    description="A repository on an OCI registry that carries an app's releases beside its images. Importing it is how an app is installed.",
    filters=filters.OciRepoFilter,
    ordering=filters.OciRepoOrder,
    pagination=True,
)
class OciRepo:
    id: auto
    name: str = strawberry_django.field(
        description="The repository, as it was imported."
    )
    registry: str = strawberry_django.field(
        description="The registry host, e.g. ghcr.io."
    )
    repository: str = strawberry_django.field(
        description="The repository path on the registry, e.g. org/app."
    )
    channels: list[str] = strawberry_django.field(
        description="The channels followed besides the releases."
    )
    flavours: list["Flavour"] = strawberry_django.field(
        description="The flavours read from this repository."
    )
    scanned_at: datetime.datetime | None = strawberry_django.field(
        description="When the registry was last read."
    )
    updated_at: datetime.datetime = strawberry_django.field(
        description="When this repository was last updated."
    )
    added_at: datetime.datetime = strawberry_django.field(
        description="When this repository was imported."
    )
    creator: User | None = strawberry_django.field(
        description="The member who imported this repository, if known."
    )
    organization: Organization = strawberry_django.field(
        description="The organization that imported this repository."
    )

    @strawberry_django.field(
        description="The repository as an image reference starts: `registry/repository`."
    )
    def reference(self) -> str:
        return self.reference

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="organization")


@strawberry_django.type(
    models.Catalog,
    description="A curated list of repositories the organization reads, e.g. arkitekt.live's default list: the ones the hub's config names (`ensured`) and the ones the organization added (`createCatalog`).",
    pagination=True,
)
class Catalog:
    id: auto
    url: str = strawberry_django.field(
        description="Where the catalog file is read from."
    )
    ensured: bool = strawberry_django.field(
        description="Whether the hub's config names it. The organization cannot remove such a catalog."
    )
    name: str = strawberry_django.field(
        description="The name the file gives, empty until it was read."
    )
    description: str = strawberry_django.field(
        description="The description the file gives."
    )
    checked_at: datetime.datetime | None = strawberry_django.field(
        description="When reading the file was last tried."
    )
    fetched_at: datetime.datetime | None = strawberry_django.field(
        description="When the file was last read without an error."
    )
    error: str | None = strawberry_django.field(
        description="Why the last read failed. The entries of the last good read are kept."
    )
    added_at: datetime.datetime = strawberry_django.field(
        description="When the organization got this catalog."
    )
    creator: User | None = strawberry_django.field(
        description="The member who added it; none for a catalog the config names."
    )
    organization: Organization = strawberry_django.field(
        description="The organization reading this catalog."
    )
    entries: list["CatalogEntry"] = strawberry_django.field(
        description="The repositories the catalog lists."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors, description=DESCRIPTORS_DESCRIPTION
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="organization")


@strawberry_django.type(
    models.CatalogEntry,
    description="A repository a catalog of the organization lists. Importing it (`importCatalogEntry`) imports it as `importRepo` or `createGithubRepo` would; listing it trusts nothing, a release is still approved before it is deployed.",
    filters=filters.CatalogEntryFilter,
    ordering=filters.CatalogEntryOrder,
    pagination=True,
)
class CatalogEntry:
    id: auto
    key: str = strawberry_django.field(
        description="The entry's identity in its catalog, the same across reads."
    )
    reference: str = strawberry_django.field(
        description="The repository: `registry/repository` for an OCI entry, `owner/repo:branch` for a GitHub one."
    )
    channels: list[str] = strawberry_django.field(
        description="The channels an import of an OCI entry follows besides the releases."
    )
    name: str = strawberry_django.field(description="The name the catalog gives.")
    description: str = strawberry_django.field(
        description="What the catalog says the repository is."
    )
    tags: list[str] = strawberry_django.field(description="The catalog's tags for it.")
    logo_url: str | None = strawberry_django.field(
        description="A public URL of a logo, as the catalog gives it."
    )
    homepage: str | None = strawberry_django.field(
        description="Where to read more about it."
    )
    maintainer: str | None = strawberry_django.field(description="Who maintains it.")
    catalog: Catalog = strawberry_django.field(description="The catalog listing it.")
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors, description=DESCRIPTORS_DESCRIPTION
    )

    @strawberry_django.field(description="How the repository is read.", only=["kind"])
    def kind(self) -> enums.CatalogEntryKind:
        return enums.CatalogEntryKind(self.kind)

    @strawberry_django.field(
        description="The OCI repository the organization imported from this entry, if it did.",
        only=["kind", "reference"],
    )
    def oci_repo(self, info: Info) -> Optional["OciRepo"]:
        if self.kind != enums.CatalogEntryKind.OCI.value:
            return None
        registry, _, repository = self.reference.partition("/")
        return models.OciRepo.objects.filter(
            registry=registry,
            repository=repository,
            organization=info.context.request.organization,
        ).first()

    @strawberry_django.field(
        description="The GitHub repository the organization tracks from this entry, if it does.",
        only=["kind", "reference"],
    )
    def github_repo(self, info: Info) -> Optional["GithubRepo"]:
        if self.kind != enums.CatalogEntryKind.GITHUB.value:
            return None
        user, _, rest = self.reference.partition("/")
        repo, _, branch = rest.partition(":")
        return models.GithubRepo.objects.filter(
            user=user,
            repo=repo,
            branch=branch,
            organization=info.context.request.organization,
        ).first()

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="catalog__organization")


GithubRepoStats, GithubRepoStatsResolver = create_stats_type(
    model=models.GithubRepo,
    filters=filters.GithubRepoFilter,
    allowed_fields={
        "created_at": "created_at",
    },
    allowed_datetime_fields={"created_at": "created_at"},
    prescope=build_prescoper(field="organization"),
)


#: What a flavour's blok is drawn from: read with every field that builds a `FlavourBlok`.
BLOK_FIELDS = ("id", "bloks", "blok_renders")
#: ...and, for an action's logo, which blok draws which action.
ACTION_LOGO_FIELDS = (*BLOK_FIELDS, "action_logos", "created_at")


@strawberry.type(
    description=(
        "A blok a flavour's app brings: its logo, an action's logo (a LOGO blok whose root says `kind=\"action\"`), a panel (PANEL) or a scene (SCENE). Its source is parsed into `componentTree` when the flavour is imported; nothing of it runs here."
    )
)
class FlavourBlok:
    id: strawberry.ID = strawberry.field(
        description="`<flavour id>:<key>`: what `flavourBlok` finds it by."
    )
    flavour_id: strawberry.ID = strawberry.field(
        description="The flavour whose app brings this blok."
    )
    key: str = strawberry.field(
        description="The key the app declared this blok under, unique within it."
    )
    context: rkenums.ComponentContext = strawberry.field(
        description="What draws it, as its `<Blok context=...>` says."
    )
    kind: str | None = strawberry.field(
        description="The kind its `<Blok>` root says: `agent` for the app's own bloks and logo, `action` for an action's logo. Null when its source does not parse."
    )
    default: bool = strawberry.field(
        description="Whether it is its app's default for its context (the app's logo is its default LOGO)."
    )
    description: str | None = strawberry.field(
        description="What the app says the blok shows."
    )
    hash: str = strawberry.field(
        description="A SHA-256 of what the blok draws: its component tree, context and what it declares beside it. Two bloks with the same hash draw the same thing, so a client may keep what it drew under it."
    )
    component_tree: JSON | None = strawberry.field(
        description="The whole component tree as one JSON value (a list of roots) in the wire spelling (snake_case keys), as rekuest serves `Blok.componentTree`. Null when the source does not parse."
    )
    vocab: int | None = strawberry.field(
        description="The blok language version it speaks; null for a blok an app brought before blok language v2."
    )
    demo: JSON | None = strawberry.field(description="What a preview renders it with.")
    for_model: str | None = strawberry.field(
        description="The model ('sha256:...') this blok decorates, if any."
    )
    for_node: str | None = strawberry.field(
        description="The node of `forModel` it attaches to; the model's root when null."
    )
    parse_error: str | None = strawberry.field(
        description="Why the blok's source does not parse, or null."
    )


def flavour_blok(flavour: models.Flavour, blok: dict) -> FlavourBlok:
    """``blok`` of ``flavour.bloks`` as served; rendered here when the flavour has no render stored yet."""
    render = (flavour.blok_renders or {}).get(blok["key"]) or repo_bloks.render_blok(
        blok
    )
    return FlavourBlok(
        id=strawberry.ID(f"{flavour.id}:{blok['key']}"),
        flavour_id=strawberry.ID(str(flavour.id)),
        key=blok["key"],
        context=rkenums.ComponentContext(blok.get("context") or "PANEL"),
        kind=repo_bloks.root_kind(render["component_tree"]),
        default=bool(blok.get("default")),
        description=blok.get("description"),
        hash=render["hash"],
        component_tree=render["component_tree"],
        vocab=blok.get("vocab"),
        demo=blok.get("demo"),
        for_model=blok.get("for_model"),
        for_node=blok.get("for_node"),
        parse_error=render["parse_error"],
    )


def flavour_bloks(
    flavour: models.Flavour, context: rkenums.ComponentContext | None = None
) -> list[FlavourBlok]:
    """The bloks of ``flavour``, in the order its app declared them; of ``context`` only, when given."""
    wanted = context.value if context is not None else None
    return [
        flavour_blok(flavour, blok)
        for blok in flavour.bloks or []
        if blok.get("key") and (wanted is None or blok.get("context") == wanted)
    ]


def logo_of(flavour: models.Flavour) -> FlavourBlok | None:
    """A flavour's app logo: its default agent LOGO blok, or its first (an action's logo is a LOGO too)."""
    renders = flavour.blok_renders or {}

    def kind(blok: dict) -> str | None:
        render = renders.get(blok["key"]) or repo_bloks.render_blok(blok)
        return repo_bloks.root_kind(render["component_tree"])

    logos = [
        blok
        for blok in flavour.bloks or []
        if blok.get("key") and blok.get("context") == "LOGO" and kind(blok) == "agent"
    ]
    logos.sort(key=lambda blok: not blok.get("default"))
    return flavour_blok(flavour, logos[0]) if logos else None


#: An app's deployments, through its releases and their flavours.
APP_DEPLOYMENTS = "releases__flavours__deployments"
#: ``@kabinet/gpu`` of a flavour without an accelerator, and of one requiring several vendors'
#: (``kabinet_server.descriptors``).
NO_GPU = "none"
SEVERAL_GPUS = "multiple"
#: The distinct ``@kabinet/gpu`` of an app's flavours, in one aggregate.
APP_GPUS = ArrayAgg(
    KeyTextTransform("@kabinet/gpu", "releases__flavours__stored_descriptors"),
    distinct=True,
    default=[],
)


newest_releases = filters.newest_releases


def app_gpus(app: models.App) -> set[str]:
    """The ``@kabinet/gpu`` values of an app's flavours: the annotation, or one query without it."""
    if hasattr(app, "_gpus"):
        return {gpu for gpu in app._gpus if gpu}
    values = models.Flavour.objects.filter(release__app=app).values_list(
        "stored_descriptors", flat=True
    )
    gpus = (
        descriptors.get("@kabinet/gpu")
        for descriptors in values
        if isinstance(descriptors, dict)
    )
    return {gpu for gpu in gpus if isinstance(gpu, str) and gpu}


_T = TypeVar("_T")


def prefetched(
    instance: object, attr: str, fallback: Callable[[], Iterable[_T]]
) -> list[_T]:
    """What a `Prefetch(to_attr=attr)` stored on ``instance``; ``fallback()`` when it did not run."""
    if hasattr(instance, attr):
        return getattr(instance, attr)
    return list(fallback())


@strawberry_django.type(
    models.App,
    filters=filters.AppFilter,
    ordering=filters.AppOrder,
    pagination=True,
    description="An application, identified by a globally unique, reverse-domain identifier (e.g. live.arkitekt.app).",
)
class App:
    id: auto
    identifier: str = strawberry_django.field(
        description="The globally unique, reverse-domain identifier of the app."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors, description=DESCRIPTORS_DESCRIPTION
    )
    releases: list["Release"] = strawberry_django.field(
        description=(
            "The versions of this app. Filter, order and paginate them exactly like the root `releases` query -- an app page reads them from here instead of fetching every release and grouping client-side. There is no implicit ordering; ask for `releasedAt` to get them newest first."
        )
    )

    @strawberry_django.field(
        description="This app's stored vector, as `<model id>:<floats>`. Null until it has been indexed."
    )
    def embedding(self) -> Embedding | None:
        return embedding_of(self)

    @strawberry_django.field(
        description="The app's newest release, by `releasedAt` (a channel build counts as a release). Null for an app without releases.",
        prefetch_related=[
            lambda info: Prefetch(
                "releases",
                queryset=optimize(newest_releases(), info),
                to_attr="newest_releases",
            )
        ],
    )
    def latest_release(self) -> Optional["Release"]:
        newest = prefetched(
            self, "newest_releases", lambda: newest_releases().filter(app=self)
        )
        return newest[0] if newest else None

    @strawberry_django.field(
        description="How many releases the app has: a count, without listing them.",
        annotate={"_release_count": Count("releases", distinct=True)},
    )
    def release_count(self) -> int:
        if hasattr(self, "_release_count"):
            return self._release_count
        return self.releases.count()

    @strawberry_django.field(
        description="How many deployments the app's flavours have, of any release and in any status: 0 for an app that is not installed (and for a guest of the organization: where it runs is never shared).",
        annotate={"_deployment_count": Count(APP_DEPLOYMENTS, distinct=True)},
    )
    def deployment_count(self, info: Info) -> int:
        if guest_of(info) is not None:
            return 0
        if hasattr(self, "_deployment_count"):
            return self._deployment_count
        return models.Deployment.objects.filter(flavour__release__app=self).count()

    @strawberry_django.field(
        description="How many of the app's deployments are RUNNING (0 for a guest of the organization: where it runs is never shared).",
        annotate={
            "_running_count": Count(
                APP_DEPLOYMENTS,
                filter=Q(
                    **{f"{APP_DEPLOYMENTS}__status": enums.PodStatus.RUNNING.value}
                ),
                distinct=True,
            )
        },
    )
    def running_count(self, info: Info) -> int:
        if guest_of(info) is not None:
            return 0
        if hasattr(self, "_running_count"):
            return self._running_count
        return models.Deployment.objects.filter(
            flavour__release__app=self, status=enums.PodStatus.RUNNING.value
        ).count()

    @strawberry_django.field(
        description="What the app's flavours run on: GPU when one requires an accelerator, CPU when one runs without. Read from the flavours' required selectors (`@kabinet/gpu`); empty for an app without flavours.",
        annotate={"_gpus": APP_GPUS},
    )
    def hardware(self) -> list[enums.AppHardware]:
        gpus = app_gpus(self)
        hardware = []
        if any(gpu != NO_GPU for gpu in gpus):
            hardware.append(enums.AppHardware.GPU)
        if NO_GPU in gpus:
            hardware.append(enums.AppHardware.CPU)
        return hardware

    @strawberry_django.field(
        description="The accelerators the app's flavours require, one entry per vendor (cuda, rocm, oneapi), as `@kabinet/gpu` names them. A flavour that requires several vendors at once is a GPU flavour but names none here.",
        annotate={"_gpus": APP_GPUS},
    )
    def accelerators(self) -> list[str]:
        return sorted(
            gpu for gpu in app_gpus(self) if gpu not in (NO_GPU, SEVERAL_GPUS)
        )

    @strawberry_django.field(
        description="The services any of the app's flavours require (e.g. `live.arkitekt.mikro`), sorted.",
        prefetch_related=[
            Prefetch(
                "releases",
                queryset=models.Release.objects.only("id", "app_id").prefetch_related(
                    Prefetch(
                        "flavours",
                        queryset=models.Flavour.objects.only(
                            "id", "release_id", "requirements"
                        ),
                        to_attr="service_flavours",
                    )
                ),
                to_attr="service_releases",
            )
        ],
    )
    def services(self) -> list[str]:
        flavours = [
            flavour
            for release in prefetched(
                self, "service_releases", lambda: self.releases.only("id")
            )
            for flavour in prefetched(
                release,
                "service_flavours",
                lambda release=release: release.flavours.only("id", "requirements"),
            )
        ]
        return sorted(
            {
                requirement["service"]
                for flavour in flavours
                if isinstance(flavour.requirements, list)
                for requirement in flavour.requirements
                if requirement.get("service")
            }
        )

    @strawberry_django.field(
        description="The app's logo: the LOGO blok of its newest release that brings one.",
        prefetch_related=[
            Prefetch(
                "releases",
                queryset=models.Release.objects.order_by(
                    "-released_at"
                ).prefetch_related(
                    Prefetch(
                        "flavours",
                        queryset=models.Flavour.objects.only(
                            *BLOK_FIELDS, "release_id"
                        ),
                        to_attr="logo_flavours",
                    )
                ),
                to_attr="logo_releases",
            )
        ],
    )
    def logo_blok(self) -> FlavourBlok | None:
        for release in prefetched(
            self, "logo_releases", lambda: self.releases.order_by("-released_at")
        ):
            for flavour in prefetched(
                release,
                "logo_flavours",
                lambda release=release: release.flavours.only(*BLOK_FIELDS),
            ):
                logo = logo_of(flavour)
                if logo:
                    return logo
        return None

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset)


@strawberry.type(
    description="A service apps require, and how many of the counted apps have a flavour that requires it."
)
class ServiceCount:
    service: str = strawberry.field(
        description="The service, e.g. `live.arkitekt.mikro`."
    )
    apps: int = strawberry.field(description="How many of the apps require it.")


@strawberry.type(
    description="The store's totals over every app a filter keeps, not a page of them."
)
class AppStoreTotals:
    apps: int = strawberry.field(description="How many apps.")
    actions: int = strawberry.field(
        description="How many distinct actions their newest releases bring."
    )
    flavours: int = strawberry.field(
        description="How many flavours their newest releases have."
    )
    running: int = strawberry.field(
        description="How many of their deployments (of any release) are RUNNING."
    )
    services: list[ServiceCount] = strawberry.field(
        description="The services any of their flavours require, most required first, then by name."
    )


@strawberry_django.type(
    models.Release,
    filters=filters.ReleaseFilter,
    ordering=filters.ReleaseOrder,
    pagination=True,
    description="A specific version of an app, bundling the flavours that can be deployed for it.",
)
class Release:
    id: auto
    version: str = strawberry_django.field(
        description="The semantic version of this release."
    )
    app: App = strawberry_django.field(description="The app this release belongs to.")
    scopes: list[str] = strawberry_django.field(
        description="The OAuth2 scopes this release requires."
    )
    original_logo: str | None = strawberry_django.field(
        description="The original (upstream) logo URL of this release."
    )
    entrypoint: str = strawberry_django.field(
        description="The entrypoint used to start the app."
    )
    channel: str | None = strawberry_django.field(
        description="The channel this is the latest build of. Null for a release proper, which never changes."
    )
    revision: str | None = strawberry_django.field(
        description="The source revision this release was built from, when its publisher said."
    )
    released_at: datetime.datetime = strawberry_django.field(
        description="When this release was made: what an app's newest release and `AppOrder.releasedAt` go by."
    )
    flavours: list["Flavour"] = strawberry_django.field(
        description="The flavours (buildable variants) available for this release."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors,
        description=DESCRIPTORS_DESCRIPTION,
        only=["stored_descriptors"],
    )

    @strawberry_django.field(
        description="The stored logo of this release: the path of the ingested media, or null while none has been ingested.",
        select_related=["logo"],
    )
    def logo(self) -> str | None:
        # `Release.logo` is a ForeignKey to `MediaStore`, but the field was declared as a
        # `String`. Nothing has ever populated it -- `parse_config` writes the manifest's
        # URL to `original_logo` -- so the mismatch never surfaced; the first release to
        # get a stored logo would have handed a `MediaStore` to a String field.
        return stored_logo(self.logo)

    deployments: list["Deployment"] = strawberry_django.field(
        description="The deployments that run a flavour of this release."
    )

    # `installed`, `description` and `colour` used to sit here and were placeholders
    # shipped as API: `installed` returned `True` unconditionally, `description`
    # returned a fixed sentence about "a basic app", and `colour` returned the literal
    # "#254d11" for every release. Nothing behind them was ever built, so they are gone
    # rather than left telling every client the same thing about every row.
    #
    # `deployments` also sat here as a hand-written resolver and is now the declarative
    # field above. It did `models.Deployment.objects.filter(flavour__release=self)`,
    # which was the one reachable read in this module that skipped organization scoping
    # -- a Deployment is scoped by `backend__organization`, independent of the Release's
    # `app__organization` -- and issued a fresh unoptimized query per Release row.

    @strawberry_django.field(
        description="The display name of this release, in the form 'identifier:version'."
    )
    def name(self, info: Info) -> str:
        return self.app.identifier + ":" + self.version

    approvals: list["ReleaseApproval"] = strawberry_django.field(
        description="Standing approvals to run this release, newest first."
    )

    @strawberry_django.field(
        description="The release's logo: the LOGO blok of the first of its flavours that brings one.",
        prefetch_related=[
            Prefetch(
                "flavours",
                queryset=models.Flavour.objects.only(*BLOK_FIELDS, "release_id"),
                to_attr="logo_flavours",
            )
        ],
    )
    def logo_blok(self) -> FlavourBlok | None:
        for flavour in prefetched(
            self, "logo_flavours", lambda: self.flavours.only(*BLOK_FIELDS)
        ):
            logo = logo_of(flavour)
            if logo:
                return logo
        return None

    @strawberry_django.field(
        description="The digest an approval of this release is pinned to (identity, scopes, requirements, settings, capabilities, images). Changes whenever the release is re-published differently."
    )
    def approval_digest(self, info: Info) -> str:
        from bridge.approvals import release_digest

        return release_digest(self)

    @strawberry_django.field(
        description="Whether every flavour image is addressed by content digest. If not, a rebuild pushed under the same tag is not detected by the approval digest."
    )
    def digest_pinned(self, info: Info) -> bool:
        from bridge.approvals import release_is_pinned

        return release_is_pinned(self)

    @strawberry_django.field(
        description="The settings the release's flavours read from Lok, by key: secrets among them are read as whoever installs it."
    )
    def settings(self, info: Info) -> list["ReleaseSetting"]:
        from bridge.approvals import release_settings

        return as_settings(release_settings(cast(models.Release, self)))

    @strawberry_django.field(
        description="What the release's flavours must be granted where they run. Null when the release is from before one could say so: that it needs none is then not known."
    )
    def capabilities(self, info: Info) -> list["Capability"] | None:
        from bridge.approvals import release_capabilities

        stated = release_capabilities(cast(models.Release, self))
        return None if stated is None else as_capabilities(stated)

    @strawberry_django.field(
        description="The newer release an app running this one can be updated to, and what it asks for besides. Null when this is the newest. By version, without pre-releases; on a channel, its latest build."
    )
    def update(self, info: Info) -> Optional["ReleaseUpdate"]:
        from bridge.updates import update_of

        found = update_of(cast(models.Release, self))
        if found is None:
            return None
        return ReleaseUpdate(
            release=cast(Release, found.release),
            scopes=found.scopes,
            requirements=[Requirement(**r) for r in found.requirements],
            settings=as_settings(found.settings),
            capabilities=as_capabilities(found.capabilities),
            asks_for_more=bool(
                found.scopes
                or found.requirements
                or found.settings
                or found.capabilities
            ),
        )

    @strawberry_django.field(
        description="The subject manifest to pre-authorize in lok (createMandate): identifier, version, scopes, and the union of flavour requirements and settings."
    )
    def mandate_manifest(self, info: Info) -> scalars.UntypedParams:
        from bridge.approvals import release_requirements, release_settings

        manifest = {
            "identifier": self.app.identifier,
            "version": self.version,
            "scopes": list(self.scopes or []),
            "requirements": release_requirements(self),
        }
        # Only when declared: an older Lok's mandate input may refuse the key.
        if settings := release_settings(cast(models.Release, self)):
            manifest["settings"] = settings
        return cast(scalars.UntypedParams, manifest)

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        # Release has no direct organization; it inherits it via app__organization.
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.Deployment,
    filters=filters.DeploymentFilter,
    ordering=filters.DeploymentOrder,
    pagination=True,
    description="A flavour scheduled to run on a particular backend.",
)
class Deployment:
    id: auto
    flavour: "Flavour" = strawberry_django.field(
        description="The flavour that is deployed."
    )
    backend: "Backend" = strawberry_django.field(
        description="The backend this deployment runs on."
    )
    local_id: strawberry.ID = strawberry_django.field(
        description="The identifier of this deployment as known to the backend."
    )
    status: enums.PodStatus = strawberry_django.field(
        description="The current lifecycle status of this deployment."
    )
    approval: Optional["ReleaseApproval"] = strawberry_django.field(
        description="The approval this deployment was made under."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors,
        description=DESCRIPTORS_DESCRIPTION,
        only=["stored_descriptors"],
    )

    # `api_token` used to be declared here as a non-null `String!`. The Deployment model
    # has no such field, so selecting it raised `AttributeError` -- and had it resolved,
    # it would have handed the pod's authentication secret to every member of the
    # organization who can read a Deployment.

    @strawberry_django.field(
        description="The display name of this deployment, combining backend and flavour names."
    )
    def name(self) -> str:
        return self.backend.name + "-" + self.flavour.name

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        # Deployment has no direct organization. This comment used to say it is scoped
        # by `backend__organization`, but no field is passed, so `organization_path`
        # picks the first required FK in declaration order -- `flavour` -- and the path
        # is actually `flavour__release__app__organization`. Named explicitly now, so it
        # cannot change under a field reordering.
        #
        # Both FKs are the caller's own organization at creation time
        # (`create_deployment` resolves the backend from the request and the flavour
        # through `aget_for_org`), so the two paths agree in practice; the flavour is
        # named because that is what has been enforced.
        return build_prescoped_queryset(
            info, queryset, field="flavour__release__app__organization"
        )


@strawberry.experimental.pydantic.interface(
    selectors.BaseSelector,
    description="A selector expresses a hardware (or capability) requirement that a backend must satisfy to run a flavour.",
)
class Selector:
    """A selector expresses a hardware requirement that a backend must satisfy to run a flavour."""

    kind: str
    required: bool
    weight: int


@strawberry.experimental.pydantic.type(
    selectors.CudaSelector,
    description="Requires a CUDA-capable (NVIDIA) GPU on the backend.",
)
class CudaSelector(Selector):
    """Requires a CUDA-capable (NVIDIA) GPU on the backend."""

    compute_capability: str | None = None
    cuda_version: str | None = None
    memory: int | None = None
    count: int | None = None
    cuda_cores: int | None = None


@strawberry.experimental.pydantic.type(
    selectors.RocmSelector,
    description="Requires a ROCm-capable (AMD) GPU on the backend.",
)
class RocmSelector(Selector):
    """Requires a ROCm-capable (AMD) GPU on the backend."""

    api_version: str | None = None
    api_thing: str | None = None


@strawberry.experimental.pydantic.type(
    selectors.OneApiSelector,
    description="Requires a oneAPI-capable (Intel) accelerator on the backend.",
)
class OneApiSelector(Selector):
    """Requires a oneAPI-capable (Intel) accelerator on the backend."""

    oneapi_version: str | None = None


@strawberry.experimental.pydantic.type(
    selectors.CpuSelector,
    description="Requires CPU resources on the backend.",
)
class CPUSelector(Selector):
    """Requires CPU resources on the backend."""

    min_count: int | None = None
    frequency: float | None = None
    arch: str | None = None


@strawberry.experimental.pydantic.type(
    selectors.RamSelector,
    description="Requires a minimum amount of system memory on the backend.",
)
class RAMSelector(Selector):
    """Requires a minimum amount of system memory on the backend."""

    min: int | None = None


@strawberry.experimental.pydantic.type(
    selectors.LabelSelector,
    description="Requires the backend resource to carry a qualifier (the nodeSelector analog).",
)
class LabelSelector(Selector):
    """Requires the backend resource to carry a qualifier."""

    key: str
    value: str | None = None


@strawberry.type(
    description="A value the app reads from Lok at run time (an API key, a license), bound when it is approved or installed."
)
class ReleaseSetting:
    key: str = strawberry.field(description="The key the app looks the value up by.")
    kind: str | None = strawberry.field(
        default=None,
        description="What the value is: a value of this kind is bound to it.",
    )
    description: str | None = strawberry.field(
        default=None, description="Shown to the user."
    )
    secret: bool = strawberry.field(
        default=False,
        description="A secret (an API key, a license) the app reads as you.",
    )
    optional: bool = strawberry.field(
        default=False, description="Whether the app still runs without it."
    )
    has_default: bool = strawberry.field(
        default=False, description="Whether the app brings a value of its own."
    )


@strawberry.type(
    description="Something a flavour must be granted where it runs: a device, a folder, shared memory, the internet. Which fields are set depends on the kind."
)
class Capability:
    kind: str = strawberry.field(
        description="container_engine, device, folder, host_network, internet, linux_capability or shared_memory; a newer release may name another."
    )
    name: str = strawberry.field(description="What it is called within the flavour.")
    description: str | None = strawberry.field(
        default=None, description="Why the app needs it."
    )
    required: bool = strawberry.field(
        default=True, description="Whether the app does not run without it."
    )
    target: str | None = strawberry.field(
        default=None,
        description="Where a socket, device or folder appears in the container.",
    )
    read_only: bool | None = strawberry.field(
        default=None, description="folder: whether the app only reads it."
    )
    device_class: str | None = strawberry.field(
        default=None, description="device: video, serial, usb, dri or other."
    )
    cap: str | None = strawberry.field(
        default=None, description="linux_capability: which, without `CAP_`."
    )
    min: int | None = strawberry.field(
        default=None, description="shared_memory: how much, in MB."
    )
    hosts: list[str] = strawberry.field(
        default_factory=list,
        description="internet: the hosts it reaches; none is any. Declared by the app, not enforced.",
    )


def as_capabilities(stored: list[dict]) -> list[Capability]:
    """Capabilities as a flavour stores them, as the API shows them."""
    return [Capability(**capability) for capability in stored]


def as_settings(stored: list[dict]) -> list[ReleaseSetting]:
    """Settings as an inspection stores them, as the API shows them."""
    return [
        ReleaseSetting(
            key=s["key"],
            kind=s.get("kind"),
            description=s.get("description"),
            secret=bool(s.get("secret")),
            optional=bool(s.get("optional")),
            has_default=s.get("default") is not None,
        )
        for s in stored
        if s.get("key")
    ]


@strawberry.type(
    description="A service that a flavour requires in order to run (e.g. mikro, rekuest)."
)
class Requirement:
    key: str = strawberry.field(
        description="The key identifying this requirement within the flavour."
    )
    service: str = strawberry.field(description="The name of the required service.")
    description: str | None = strawberry.field(
        default=None,
        description="An optional human-readable description of the requirement.",
    )
    optional: bool = strawberry.field(
        default=False,
        description="Whether the flavour can still run if this service is unavailable.",
    )
    version: str | None = strawberry.field(
        default=None,
        description="The versions of the service the app was written for, as a specifier ('>=12.1,<14'). Advisory: an instance outside it is still used.",
    )


@strawberry.type(
    description="A newer release of an app, and what it asks for that the one before it did not."
)
class ReleaseUpdate:
    release: Release = strawberry.field(description="The newer release.")
    scopes: list[str] = strawberry.field(description="The scopes it asks for besides.")
    requirements: list[Requirement] = strawberry.field(
        description="The services it uses besides."
    )
    settings: list[ReleaseSetting] = strawberry.field(
        description="The settings it reads besides, or reads as another kind."
    )
    capabilities: list[Capability] = strawberry.field(
        description="What it must be granted besides, or on other terms."
    )
    asks_for_more: bool = strawberry.field(
        description="Whether it asks for anything besides: if not, only the images change."
    )


@strawberry_django.type(
    models.DockerImage,
    filters=filters.DockerImageFilter,
    ordering=filters.DockerImageOrder,
    pagination=True,
    description="A reference to a built Docker image.",
)
class DockerImage:
    image_string: str = strawberry_django.field(
        description="The fully-qualified image reference (registry/name:tag)."
    )
    build_at: datetime.datetime = strawberry_django.field(
        description="When this image was built."
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.Flavour,
    description="A buildable variant of a release: a specific Docker image together with the selectors and requirements needed to run it.",
    filters=filters.FlavourFilter,
    ordering=filters.FlavourOrder,
    pagination=True,
)
class Flavour:
    id: auto
    name: str = strawberry_django.field(
        description="The name of this flavour (e.g. 'vanilla', 'cuda')."
    )
    image: DockerImage = strawberry_django.field(
        description="The Docker image this flavour deploys."
    )
    release: Release = strawberry_django.field(
        description="The release this flavour belongs to."
    )
    deployments: list[Deployment] = strawberry_django.field(
        description="The deployments that run this flavour."
    )
    definitions: list["Definition"] = strawberry_django.field(
        description="The action definitions this flavour provides."
    )
    manifest: scalars.UntypedParams = strawberry_django.field(
        description="The raw app manifest this flavour was built from."
    )
    bloks: scalars.UntypedParams = strawberry_django.field(
        description="Blok implementation manifests declared by this flavour's inspection (rekuest_core BlokImplementationInput shape): the app's logo, its actions' logos, panels and scenes."
    )

    @strawberry_django.field(
        description="The files this flavour's app brings, as its inspection declared them (name, kind, ref, size, and the path in the image or an https source).",
        only=["inspection"],
    )
    def assets(self) -> scalars.UntypedParams:
        return (self.inspection or {}).get("assets", [])

    @strawberry_django.field(
        description="The bloks this flavour's app brings, parsed and ready to draw, in the order it declared them; of one context only when `context` is given.",
        only=["bloks", "blok_renders"],
    )
    def blok_implementations(
        self, context: rkenums.ComponentContext | None = None
    ) -> list[FlavourBlok]:
        return flavour_bloks(self, context)

    @strawberry_django.field(
        description="This flavour's app logo: its default LOGO blok, or its first.",
        only=["bloks", "blok_renders"],
    )
    def logo_blok(self) -> FlavourBlok | None:
        return logo_of(self)

    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors,
        description=DESCRIPTORS_DESCRIPTION,
        only=["stored_descriptors"],
    )

    @strawberry_django.field(
        description="This flavour's stored vector, as `<model id>:<floats>`. Null until it has been indexed."
    )
    def embedding(self) -> Embedding | None:
        return embedding_of(self)

    @strawberry_django.field(
        description="The stored logo of this flavour, which is its release's.",
        select_related=["release__logo"],
    )
    def logo(self) -> str | None:
        # Declared as a model field until now -- but `logo` has only ever existed on
        # `Release`, so *selecting* this raised `'Flavour' object has no attribute 'logo'`
        # for every client that asked. A flavour is one build of a release and shows the
        # release's logo, so it is read from there rather than dropped from the API.
        return stored_logo(self.release.logo)

    @strawberry_django.field(
        # Without the hint, a list of flavours fetches each one's release on its own.
        description="The original (upstream) logo URL of this flavour, which is its release's.",
        select_related=["release"],
    )
    def original_logo(self) -> str | None:
        return self.release.original_logo

    @strawberry_django.field(
        description="The GitHub repository this flavour was built from, if it came from one."
    )
    def repo(self, info: Info) -> GithubRepo | None:
        # `self.repo` is the MTI parent. It is null for a flavour registered straight
        # from a built image via `createAppImage`, and the `githubrepo` child row is
        # absent for any other kind of Repo -- both of which used to raise against a
        # non-null return type.
        repo = self.repo
        if repo is None:
            return None
        return getattr(repo, "githubrepo", None)

    @strawberry_django.field(
        description="The imported OCI repository this flavour was read from, if it came from one."
    )
    def source(self, info: Info) -> OciRepo | None:
        repo = self.repo
        if repo is None:
            return None
        return getattr(repo, "ocirepo", None)

    @strawberry_django.field(
        description="The hardware/capability selectors a backend must satisfy to run this flavour."
    )
    def selectors(self, info: Info) -> list[types.Selector]:
        return self.get_selectors()

    @strawberry_django.field(
        description="What the deployer must grant it. Null when its release is from before one could say so."
    )
    def capabilities(self) -> list[Capability] | None:
        stored = self.capabilities
        return None if stored is None else as_capabilities(stored)

    @strawberry_django.field(
        description="The services this flavour requires in order to run."
    )
    def requirements(self) -> list[Requirement]:
        # The writer stores a list (`bridge/repo/db.py`), but the model default used to
        # be `dict`. Iterating a dict yields its keys, so `Requirement(**"some-key")`
        # raised `TypeError` on every row that kept the default. The default is a list
        # now; this stays defensive for rows written before that migration.
        stored = self.requirements
        if not isinstance(stored, list):
            return []
        return [Requirement(**i) for i in stored]

    # `description` used to sit here returning the literal " No description provided"
    # for every flavour. Removed rather than left as API-shaped filler.

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        # Flavour has no direct organization; it inherits it via release__app__organization.
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.Collection,
    filters=filters.CollectionFilter,
    ordering=filters.CollectionOrder,
    pagination=True,
    description="A named grouping of related action definitions.",
)
class Collection:
    id: auto
    name: str = strawberry_django.field(description="The name of this collection.")
    description: str = strawberry_django.field(
        description="A description of this collection."
    )
    defined_at: datetime.datetime = strawberry_django.field(
        description="When this collection was defined."
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.Protocol,
    filters=filters.ProtocolFilter,
    ordering=filters.ProtocolOrder,
    pagination=True,
    description="An interface that an action definition can implement (e.g. Predicate).",
)
class Protocol:
    id: auto
    name: str = strawberry_django.field(description="The name of this protocol.")
    description: str = strawberry_django.field(
        description="A description of this protocol."
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.Definition,
    filters=filters.DefinitionFilter,
    ordering=filters.DefinitionOrder,
    pagination=True,
    description="An action definition: the abstract, hashed description of an RPC task that a flavour provides.",
)
class Definition:
    id: strawberry.ID
    hash: rkscalars.ActionHash = strawberry_django.field(
        description="The unique hash identifying this action definition."
    )
    name: str = strawberry_django.field(
        description="The cleartext name of this action."
    )
    kind: rkenums.ActionKind = strawberry_django.field(
        description="The kind of action, e.g. a function or a generator."
    )
    description: str | None = strawberry_django.field(
        description="A human-readable description of this action."
    )
    collections: list["Collection"] = strawberry_django.field(
        description="The collections this action belongs to."
    )
    flavours: list["Flavour"] = strawberry_django.field(
        description="The flavours that provide this action."
    )
    scope: rkenums.ActionScope = strawberry_django.field(
        description="The data scope of this action (e.g. local, global or bridge)."
    )
    is_test_for: list["Definition"] = strawberry_django.field(
        description="The action definitions that this definition is a test for."
    )
    tests: list["Definition"] = strawberry_django.field(
        description="The action definitions that act as tests for this definition."
    )
    protocols: list["Protocol"] = strawberry_django.field(
        description="The protocols this action implements."
    )
    defined_at: datetime.datetime = strawberry_django.field(
        description="When this action definition was first defined."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors,
        description=DESCRIPTORS_DESCRIPTION,
        only=["stored_descriptors"],
    )

    @strawberry_django.field(description="The input ports (arguments) of this action.")
    def args(self) -> list[rtypes.ArgPort]:
        return [rmodels.ArgPortModel(**i) for i in self.args]

    @strawberry_django.field(
        description="The output ports (return values) of this action."
    )
    def returns(self) -> list[rtypes.ReturnPort]:
        return [rmodels.ReturnPortModel(**i) for i in self.returns]

    @strawberry_django.field(
        description="This definition's stored vector, as `<model id>:<floats>`. Null until it has been indexed."
    )
    def embedding(self) -> Embedding | None:
        return embedding_of(self)

    @strawberry_django.field(
        description="The apps that bring this action, each once, ordered by identifier: those with a release whose flavour provides it. What a list shows instead of every flavour of every release.",
        prefetch_related=[
            Prefetch(
                "flavours",
                queryset=models.Flavour.objects.select_related("release__app").only(
                    "id",
                    "release__id",
                    "release__app__id",
                    "release__app__identifier",
                    "release__app__organization_id",
                ),
                to_attr="app_flavours",
            )
        ],
    )
    def apps(self) -> list["App"]:
        flavours = prefetched(
            self, "app_flavours", lambda: self.flavours.select_related("release__app")
        )
        unique = {flavour.release.app.id: flavour.release.app for flavour in flavours}
        return sorted(unique.values(), key=lambda app: app.identifier)

    @strawberry_django.field(
        description=(
            "The action logo (a LOGO blok of kind `action`) that draws this action: the one `flavour`'s implementation names, or without `flavour` the one of the newest flavour providing it that names one. Null when none does."
        ),
        prefetch_related=[
            Prefetch(
                "flavours",
                queryset=models.Flavour.objects.only(*ACTION_LOGO_FIELDS),
                to_attr="logo_flavours",
            )
        ],
    )
    def logo(self, flavour: strawberry.ID | None = None) -> FlavourBlok | None:
        candidates = prefetched(
            self, "logo_flavours", lambda: self.flavours.only(*ACTION_LOGO_FIELDS)
        )
        if flavour is not None:
            candidates = [
                candidate
                for candidate in candidates
                if str(candidate.id) == str(flavour)
            ]
        for candidate in sorted(
            candidates, key=lambda candidate: candidate.created_at, reverse=True
        ):
            key = (candidate.action_logos or {}).get(self.hash)
            blok = (
                next(
                    (blok for blok in candidate.bloks or [] if blok.get("key") == key),
                    None,
                )
                if key
                else None
            )
            if blok:
                return flavour_blok(candidate, blok)
        return None

    @strawberry_django.field(
        description=(
            "Other action definitions closest to this one in meaning, nearest first (cosine "
            "distance between their vectors, this definition excluded) -- the same action "
            "shipped under two names, or the neighbourhood a definition belongs to. `filters` "
            "narrows the candidates like `definitions` does; `maxDistance` (0 identical, 1 "
            "unrelated) cuts the tail, otherwise the nearest `limit` come back however far "
            "away they are. Empty while this definition has no vector yet or semantic indexing "
            "is off. One vector scan per definition resolved, so ask for it on a definition, "
            "not on every row of a long list."
        )
    )
    def similar_definitions(
        self,
        info: Info,
        filters: filters_module.DefinitionFilter | None = None,
        limit: int = search.DEFAULT_NEIGHBOURS,
        max_distance: float | None = None,
    ) -> list["Definition"]:
        # Scoped through the same helper as every other read of this type: a hand-rolled
        # `filter(organization=...)` here is how a neighbourhood starts reaching across
        # tenants. Named and shaped like rekuest's `Action.similarActions`, which answers
        # the same question about the same kind of row.
        queryset = build_prescoped_queryset(info, models.Definition.objects.all())
        queryset = apply_filters(filters, queryset, info)
        return list(
            search.neighbours(
                queryset,
                self.embedding,
                exclude_pk=self.pk,
                limit=limit,
                threshold=max_distance,
            )
        )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.LogDump,
    filters=filters.LogDumpFilter,
    ordering=filters.LogDumpOrder,
    pagination=True,
    description="A captured snapshot of a pod's logs at a point in time.",
)
class LogDump:
    id: auto
    pod: "Pod" = strawberry_django.field(
        description="The pod these logs were captured from."
    )
    logs: str = strawberry_django.field(description="The captured log output.")
    created_at: datetime.datetime = strawberry_django.field(
        description="When these logs were captured."
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        # LogDump has no direct organization; it inherits it via pod__backend__organization.
        return build_prescoped_queryset(info, queryset)


@strawberry_django.type(
    models.Backend,
    filters=filters.BackendFilter,
    ordering=filters.BackendOrder,
    pagination=True,
    description="A deployment target (agent) registered by a client that runs pods on behalf of an organization.",
)
class Backend:
    id: auto
    user: User = strawberry_django.field(
        description="The user that registered this backend."
    )
    client: Client = strawberry_django.field(
        description="The OAuth2 client this backend authenticates as."
    )
    organization: Organization = strawberry_django.field(
        description="The organization this backend belongs to."
    )
    name: str = strawberry_django.field(
        description="The human-readable name of this backend."
    )
    kind: str = strawberry_django.field(
        description="The kind of backend (its runtime type)."
    )
    instance_id: str | None = strawberry_django.field(
        description="What tells this installation of the deployer from others on its device."
    )
    last_heartbeat: datetime.datetime = strawberry_django.field(
        description="When its deployer last declared it. A running one does so about once a minute; when it stops, the statuses of its pods go stale."
    )
    pods: list["Pod"] = strawberry_django.field(
        description="The pods currently running on this backend."
    )
    resources: list["Resource"] = strawberry_django.field(
        description="The resources declared on this backend."
    )

    @strawberry_django.field(description="The OAuth2 client ID of this backend.")
    def client_id(self) -> str:
        return self.client.client_id

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="organization")


@strawberry_django.type(
    models.Resource,
    filters=filters.ResourceFilter,
    ordering=filters.ResourceOrder,
    pagination=True,
    description="An allocatable resource on a backend (e.g. a compute slot) that pods can be scheduled onto.",
)
class Resource:
    id: auto
    backend: Backend = strawberry_django.field(
        description="The backend this resource belongs to."
    )
    resource_id: str = strawberry_django.field(
        description="The identifier of this resource as known to the backend."
    )
    name: str = strawberry_django.field(
        description="The human-readable name of this resource."
    )
    pods: list["Pod"] = strawberry_django.field(
        description="The pods scheduled onto this resource."
    )
    qualifiers: scalars.UntypedParams | None = strawberry_django.field(
        description="Free-form key/value qualifiers describing this resource."
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        # Resource has no direct organization; it inherits it from its backend.
        return build_prescoped_queryset(info, queryset, field="backend__organization")


@strawberry_django.type(
    models.Pod,
    filters=filters.PodFilter,
    ordering=filters.PodOrder,
    pagination=True,
    description="A running instance of a deployment on a backend.",
)
class Pod:
    id: auto
    resource: Resource | None = strawberry_django.field(
        description="The resource this pod is scheduled onto, if any."
    )
    backend: Backend = strawberry_django.field(
        description="The backend this pod runs on."
    )
    deployment: Deployment = strawberry_django.field(
        description="The deployment this pod is an instance of."
    )
    latest_log_dump: LogDump | None = strawberry_django.field(
        description="The most recent log dump captured from this pod."
    )
    pod_id: str = strawberry_django.field(
        description="The identifier of this pod as known to the backend."
    )
    client_id: str | None = strawberry_django.field(
        description="The OAuth2 client ID this pod authenticates as, if any."
    )
    status: enums.PodStatus = strawberry_django.field(
        description="The current lifecycle status of this pod."
    )
    descriptors: JSON = strawberry_django.field(
        resolver=resolve_descriptors,
        description=DESCRIPTORS_DESCRIPTION,
        only=["stored_descriptors"],
    )

    @strawberry_django.field(
        description="The display name of this pod, combining backend, flavour and app identifier."
    )
    def name(self) -> str:
        return (
            self.backend.name
            + "-"
            + self.deployment.flavour.name
            + "-"
            + self.deployment.flavour.release.app.identifier
        )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        # Pod has no direct organization; it inherits it from its backend.
        return build_prescoped_queryset(info, queryset, field="backend__organization")


@strawberry_django.type(
    models.ReleaseApproval,
    filters=filters.ReleaseApprovalFilter,
    pagination=True,
    description="A user's standing approval to run a release, backed by a lok agent mandate that lets a deployer issue mandate keys that run it as them.",
)
class ReleaseApproval:
    id: auto
    release: Release = strawberry_django.field(description="The approved release.")
    approver: User = strawberry_django.field(
        description="The user the deployed release will act as."
    )
    mandate_id: strawberry.ID = strawberry_django.field(
        description="The lok mandate backing this approval."
    )
    agent: str = strawberry_django.field(
        description="The deployer app the mandate names."
    )
    digest: str = strawberry_django.field(
        description="The release digest at approval time."
    )
    backends: list[Backend] = strawberry_django.field(
        description="Backends allowed to deploy under this approval. Empty means any."
    )
    created_at: datetime.datetime
    revoked_at: datetime.datetime | None = strawberry_django.field(
        description="When the approval was withdrawn."
    )

    @strawberry_django.field(
        description="The release changed since approval; nothing new may be deployed from this approval."
    )
    def is_stale(self, info: Info) -> bool:
        from bridge.approvals import is_stale

        return is_stale(self)

    @strawberry_django.field(
        description="A display name: the approved release and who approved it.",
        select_related=["release__app", "approver"],
    )
    def name(self, info: Info) -> str:
        return f"{self.release.app.identifier}:{self.release.version} (approved by {self.approver.username})"

    @strawberry_django.field(description="Not revoked and not stale: deployable.")
    def is_active(self, info: Info) -> bool:
        from bridge.approvals import is_active

        return is_active(self)

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info) -> QuerySet:
        return build_prescoped_queryset(info, queryset, field="organization")
