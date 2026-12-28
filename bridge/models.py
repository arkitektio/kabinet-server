import uuid
from typing import ClassVar

from arkitekt_service.service.described import Described
from authentikate.models import Client, Organization
from django.contrib.auth import get_user_model
from django.contrib.postgres.indexes import GinIndex
from django.db import models

from bridge.datalayer import Datalayer
from bridge.fields import S3Field

# Create your models here.
from bridge.repo import selectors as rselectors
from bridge.repo.layout import DEPLOYMENTS_PATH, MANIFEST_PATH, raw_url
from embeddings import engine as embedding_engine
from embeddings.models import EmbeddedDescriptionMixin, embedding_indexes


def created_through() -> models.ForeignKey:
    """The task (koherent's) an object was created through, if a workflow created it: what
    ``shareWorkflow`` and the ``createdUnder`` filters read. Stamped on create only: an upsert
    that finds the row leaves it."""
    return models.ForeignKey(
        "koherent.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_%(class)ss",
        help_text="The task this object was created through, if any",
    )


class Repo(EmbeddedDescriptionMixin, models.Model):
    """A source of app images.

    Carries an embedding of its name (``EmbeddedDescriptionMixin``), which is all the text a
    repo has: ``user/repo:branch``. That is a weak signal compared to a definition's name and
    description, and the semantic leg of a repo search will behave accordingly.
    """

    name = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now=True)

    #: A repo has no description; its name is the whole of its text.
    embedding_source_fields = ("name",)
    #: A repo has no organization of its own: the concrete `GithubRepo` row holds it. A per-organization
    #: sweep therefore reaches the repos that are GitHub repos, which is every repo there is today.
    embedding_organization_path = "githubrepo__organization"

    class Meta:
        # The vector lives on the base table, so `GithubRepo` inherits the column and the
        # index rather than carrying its own.
        indexes = [*embedding_indexes("repo")]

    def __str__(self) -> str:
        return self.name

    # This used to declare a unique constraint on ("name", "organization") under
    # `class Config`, which Django does not read -- so it never applied. It cannot
    # simply be renamed to `Meta` either: `Repo` has no `organization` field, and the
    # constraint would fail system checks (models.E012). Organization lives on the
    # concrete subclasses; `GithubRepo` carries the constraint that matters.


class GithubRepo(Repo):
    creator = models.ForeignKey(
        get_user_model(), on_delete=models.CASCADE, null=True, blank=True
    )
    repo = models.CharField(max_length=4000)
    user = models.CharField(max_length=4000)
    branch = models.CharField(max_length=4000)
    updated_at = models.DateTimeField(auto_now=True)
    added_at = models.DateTimeField(auto_now_add=True)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="repos"
    )
    created_through = created_through()

    #: Its own column, not the base table's way round (`Repo.embedding_organization_path`).
    embedding_organization_path = "organization"

    def __str__(self) -> str:
        return f"{self.user}/{self.repo}:{self.branch}"

    @property
    def pyproject_url(self) -> str:
        return raw_url(self.user, self.repo, self.branch, "pyproject.toml")

    @property
    def readme_url(self) -> str:
        return raw_url(self.user, self.repo, self.branch, "README.md")

    @property
    def manifest_url(self) -> str:
        return raw_url(self.user, self.repo, self.branch, MANIFEST_PATH)

    @property
    def issue_url(self) -> str:
        return f"https://github.com/{self.user}/{self.repo}/issues/new"

    @property
    def kabinet_url(self) -> str:
        return self.build_kabinet_url(self.user, self.repo, self.branch)

    @classmethod
    def build_kabinet_url(cls, user: str, repo: str, branch: str) -> str:
        return raw_url(user, repo, branch, DEPLOYMENTS_PATH)

    class Meta:
        # Declared as `class Config` until now, which Django ignores, so this was never
        # enforced -- even though `create_github_repo` upserts on exactly this key.
        constraints = [
            models.UniqueConstraint(
                fields=["repo", "user", "branch", "organization"],
                name="Unique repo for url",
            )
        ]


class OciRepo(Repo):
    """A repository on an OCI registry that carries an app's releases beside its images.

    This is what a user imports to install an app: ``ghcr.io/org/app``. Each release is a
    descriptor pushed under its version, naming its images by digest; a channel is a tag that
    moves to the latest build of a branch. Nothing about it is specific to one forge.
    """

    creator = models.ForeignKey(
        get_user_model(), on_delete=models.CASCADE, null=True, blank=True
    )
    registry = models.CharField(
        max_length=1000, help_text="The registry host, e.g. ghcr.io"
    )
    repository = models.CharField(
        max_length=2000, help_text="The repository path on the registry, e.g. org/app"
    )
    channels = models.JSONField(
        default=list,
        help_text="The channel tags followed besides the releases, e.g. ['main']",
    )
    seen = models.JSONField(
        default=dict,
        help_text="Every tag already read, with the digest it pointed at then",
    )
    scanned_at = models.DateTimeField(
        null=True, blank=True, help_text="When the registry was last read"
    )
    updated_at = models.DateTimeField(auto_now=True)
    added_at = models.DateTimeField(auto_now_add=True)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="oci_repos"
    )

    #: Its own column, as on `GithubRepo`.
    embedding_organization_path = "organization"

    def __str__(self) -> str:
        return self.reference

    @property
    def reference(self) -> str:
        """The repository as an image reference starts: ``registry/repository``."""
        return f"{self.registry}/{self.repository}"

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["registry", "repository", "organization"],
                name="Unique oci repo for org",
            )
        ]


class Catalog(models.Model):
    """A curated list of repositories an organization reads, e.g. arkitekt.live's default list.

    The organization's: the hub's config names the catalogs every organization has
    (``ensure_catalogs``, ``ensured``), and an organization adds its own (``createCatalog``).
    Reading the list (``bridge.catalog``) writes its entries; nothing is tracked until the
    organization imports an entry.
    """

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="catalogs"
    )
    creator = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )
    url = models.URLField(
        max_length=2000, help_text="Where the catalog file is read from"
    )
    ensured = models.BooleanField(
        default=False,
        help_text="The hub's config names it (ensure_catalogs): the organization cannot remove it",
    )
    name = models.CharField(
        max_length=400, blank=True, default="", help_text="The name the file gives"
    )
    description = models.TextField(
        blank=True, default="", help_text="The description the file gives"
    )
    etag = models.CharField(
        max_length=400,
        blank=True,
        default="",
        help_text="The ETag of the last version read, sent back so an unchanged file is not read again",
    )
    checked_at = models.DateTimeField(
        null=True, blank=True, help_text="When reading the file was last tried"
    )
    fetched_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the file was last read (or found unchanged) without an error",
    )
    error = models.TextField(
        null=True,
        blank=True,
        help_text="Why the last read failed; the entries of the last good read are kept",
    )
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "url"], name="Unique catalog url for org"
            )
        ]

    def __str__(self) -> str:
        return self.name or self.url


class CatalogEntry(models.Model):
    """One repository a catalog lists: what an organization can import with one click."""

    catalog = models.ForeignKey(
        Catalog, on_delete=models.CASCADE, related_name="entries"
    )
    key = models.CharField(
        max_length=200,
        help_text="Unique in the catalog: the entry's identity across reads",
    )
    kind = models.CharField(
        max_length=20, help_text="How the repository is read: 'oci' or 'github'"
    )
    reference = models.CharField(
        max_length=2000,
        help_text="'registry/repository' for oci, 'owner/repo:branch' for github",
    )
    channels = models.JSONField(
        default=list, help_text="The channels an oci import follows besides releases"
    )
    name = models.CharField(max_length=400)
    description = models.TextField(blank=True, default="")
    tags = models.JSONField(default=list)
    logo_url = models.URLField(max_length=2000, null=True, blank=True)
    homepage = models.URLField(max_length=2000, null=True, blank=True)
    maintainer = models.CharField(max_length=400, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["catalog", "key"], name="Unique catalog entry key"
            )
        ]

    def __str__(self) -> str:
        return f"{self.catalog_id}#{self.key}"


class RepoBlok(models.Model):
    """A blok a GitHub repository publishes on its own, in its ``.arkitekt/bloks.yaml``.

    Written by every scan of its repository: upserted by key, gone when the file no longer
    lists it. Nothing here runs it. Installing copies it into rekuest as a custom blok that
    remembers its ``origin``, so a later scan that changes what it draws (its ``hash``) shows
    there as an update.
    """

    repo = models.ForeignKey(GithubRepo, on_delete=models.CASCADE, related_name="bloks")
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="repo_bloks"
    )
    key = models.CharField(
        max_length=100,
        help_text="Unique in its repository: what a scan finds it again by",
    )
    name = models.CharField(
        max_length=1000, help_text="The name it is installed under in rekuest"
    )
    description = models.TextField(null=True, blank=True)
    context = models.CharField(
        max_length=16,
        default="PANEL",
        help_text="What draws it, as its <Blok context=...> says (rekuest_core ComponentContext): PANEL or SCENE",
    )
    source = models.TextField(
        help_text="The blok as BSX, as the repository publishes it"
    )
    source_path = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="The file of the repository its BSX was read from; null when it is written inline",
    )
    vocab = models.PositiveSmallIntegerField(
        default=2, help_text="The blok language version it speaks; 2 is the only one"
    )
    catalogs = models.JSONField(
        default=list, help_text="The catalogs it needs, as name@version"
    )
    module = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="The module (an app's own UI extras, registered in rekuest) it renders against besides its catalogs; the Orkestrator's when null",
    )
    demo = models.JSONField(
        default=dict,
        help_text="What a preview renders it with (rekuest_core BlokDemoInput)",
    )
    dependencies = models.JSONField(
        default=list,
        help_text="The agents it draws from (rekuest_core AgentDependencyInput)",
    )
    for_model = models.CharField(max_length=71, null=True, blank=True)
    for_node = models.CharField(max_length=1000, null=True, blank=True)
    component_tree = models.JSONField(
        null=True,
        blank=True,
        help_text="Its BSX parsed (bridge/repo/bloks.py); null when it does not parse",
    )
    hash = models.CharField(
        max_length=100,
        help_text="sha256 of what it draws: its tree, context and declarations",
    )
    parse_error = models.TextField(
        null=True, blank=True, help_text="Why its BSX does not parse, or null"
    )
    updated_at = models.DateTimeField(auto_now=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["repo", "key"], name="unique_repo_blok_key")
        ]
        ordering = ["repo", "key"]

    def __str__(self) -> str:
        return f"{self.repo}#{self.key}"

    @property
    def origin(self) -> str:
        """Where it comes from, as rekuest keeps it on an installed blok: its repository and key, not this row."""
        return f"github:{self.repo.user}/{self.repo.repo}:{self.repo.branch}#{self.key}"


class App(EmbeddedDescriptionMixin, models.Model):
    """An application, identified by its reverse-domain identifier.

    The identifier is the only text an app has, so it is what gets embedded: enough for
    ``live.arkitekt.segmentation`` to sit near a search for segmentation, and no more.
    """

    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker

    identifier = models.CharField(max_length=4000)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="apps"
    )
    created_through = created_through()
    source = models.ForeignKey(
        Repo,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="apps",
        help_text="The imported repository this app's releases come from. Another repository claiming the identifier is refused.",
    )

    embedding_source_fields = ("identifier",)

    class Meta:
        # Was `class Config`, which Django ignores, so this was never enforced.
        constraints = [
            models.UniqueConstraint(
                fields=["identifier", "organization"], name="Unique app for org"
            )
        ]
        indexes = [*embedding_indexes("app")]


class S3Store(models.Model):
    path = S3Field(
        null=True, blank=True, help_text="The store of the image", unique=True
    )
    key = models.CharField(max_length=1000)
    bucket = models.CharField(max_length=1000)
    populated = models.BooleanField(default=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)


class MediaStore(S3Store):
    def put_file(self, datalayer: Datalayer, file: str) -> None:
        s3 = datalayer.s3
        s3.upload_fileobj(file, self.bucket, self.key)
        self.save()


class Release(Described):
    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker
    flavours: models.Manager  # the reverse of Flavour.release, likewise
    app = models.ForeignKey(App, on_delete=models.CASCADE, related_name="releases")
    version = models.CharField(max_length=400)
    scopes = models.JSONField(default=list)
    logo = models.ForeignKey(
        MediaStore,
        on_delete=models.CASCADE,
        related_name="releases",
        null=True,
        blank=True,
    )
    original_logo = models.CharField(
        max_length=1000, null=True, blank=True, help_text="The original logo url"
    )
    entrypoint = models.CharField(max_length=4000, default="app")
    channel = models.CharField(
        max_length=400,
        null=True,
        blank=True,
        help_text="The channel this is the latest build of. Null for a release proper, which never changes.",
    )
    revision = models.CharField(
        max_length=400,
        null=True,
        blank=True,
        help_text="The source revision this was built from",
    )
    released_at = models.DateTimeField(
        auto_now_add=True, help_text="When this release was created"
    )
    created_through = created_through()
    created_at = models.DateTimeField(
        auto_now=True, help_text="When this release was created"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["app", "version"], name="Unique release for version"
            )
        ]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="kab_release_desc_gin",
                opclasses=["jsonb_path_ops"],
            )
        ]


class DockerImage(models.Model):
    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker
    image_string = models.CharField(max_length=4000)
    build_at = models.DateTimeField(null=True, blank=True)
    vetted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now=True)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)


class Flavour(EmbeddedDescriptionMixin, Described):
    """One built variant of a release (``vanilla``, ``cuda``, ...).

    A flavour's own text is its name and the manifest it was built from. The name alone
    ("vanilla") carries almost no meaning, so the manifest -- which names the app and its
    author -- is embedded with it. Definitions remain where a semantic catalogue search is
    actually answered; this is here so a flavour list can be ranked at all.
    """

    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker

    release = models.ForeignKey(
        Release, on_delete=models.CASCADE, related_name="flavours"
    )
    name = models.CharField(max_length=400)
    deployment_id = models.CharField(max_length=400, default=uuid.uuid4)
    flavour = models.CharField(max_length=400, default="vanilla")
    selectors = models.JSONField(default=list)
    capabilities = models.JSONField(
        null=True,
        blank=True,
        help_text="What it must be granted where it runs (arkitekt-spec's capabilities); null when its release could not say.",
    )
    repo = models.ForeignKey(
        Repo, on_delete=models.CASCADE, related_name="flavours", null=True, blank=True
    )
    image = models.ForeignKey(
        DockerImage, on_delete=models.CASCADE, related_name="flavours"
    )
    builder = models.CharField(max_length=400)
    inspection = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now=True)
    deployed_at = models.DateTimeField(null=True)
    created_through = created_through()
    manifest = models.JSONField(default=dict)
    requirements = models.JSONField(default=list)
    bloks = models.JSONField(
        default=list,
        help_text="Blok implementation manifests declared by this flavour's inspection (rekuest_core BlokImplementationInput).",
    )
    blok_renders = models.JSONField(
        default=dict,
        db_default=models.Value({}, output_field=models.JSONField()),
        help_text="What each blok draws, by its key: its component tree parsed from its source, the hash of what it draws, and why its source did not parse (bridge/repo/bloks.py).",
    )
    action_logos = models.JSONField(
        default=dict,
        db_default=models.Value({}, output_field=models.JSONField()),
        help_text="The key of the action logo (a LOGO blok of kind action) each action's implementation names as its logo, by the action's definition hash.",
    )

    #: ``manifest`` is JSON, so the text pulled out of it is assembled below; it is listed
    #: here so the healer loads the column and so a manifest change re-embeds the row.
    embedding_source_fields = ("name", "manifest")
    #: A flavour belongs to the organization of its release's app.
    embedding_organization_path = "release__app__organization"

    def embedding_source_text(self) -> str | None:
        """The flavour's name, plus the app identifier and author its manifest names."""
        manifest = self.manifest or {}
        return embedding_engine.source_text(
            self.name, manifest.get("identifier"), manifest.get("author")
        )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["release", "name"], name="Unique flavour for release"
            )
        ]
        ordering = ["-created_at"]
        indexes = [
            *embedding_indexes("flavour"),
            GinIndex(
                fields=["stored_descriptors"],
                name="kab_flavour_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
        ]

    def get_selectors(self) -> list[rselectors.Selector]:
        field_json = rselectors.SelectorFieldJson(**{"selectors": self.selectors})
        return field_json.selectors


class Collection(models.Model):
    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker
    name = models.CharField(max_length=1000, help_text="The name of this Collection")
    description = models.TextField(help_text="A description for the Collection")
    defined_at = models.DateTimeField(auto_created=True, auto_now_add=True)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="collections"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "organization"], name="Unique collection for org"
            )
        ]


class Protocol(models.Model):
    name = models.CharField(max_length=1000, help_text="The name of this Protocol")
    description = models.TextField(help_text="A description for the Protocol")
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="protocols"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "organization"], name="Unique protocol for org"
            )
        ]

    def __str__(self) -> str:
        return self.name


class Definition(EmbeddedDescriptionMixin, Described):
    """Actions are abstraction of RPC Tasks. They provide a common API to deal with creating tasks.

    Carries an embedding of its name + description (``EmbeddedDescriptionMixin``) so the
    catalog's ``search`` finds definitions by what they do, not only by a substring of their name.

    See online Documentation"""

    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker

    flavours = models.ManyToManyField(
        Flavour,
        related_name="definitions",
        help_text="The flavours this Definition belongs to",
    )
    definition_version = models.CharField(
        max_length=1000,
        help_text="The version of the Action definition",
        default="0.0.1",
    )

    hash = models.CharField(
        max_length=1000,
        help_text="The hash of the Action (unique within an organization)",
    )
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="definitions"
    )
    created_through = created_through()
    # An instance reads it as a manager; without Django stubs the checker sees the field.
    collections: models.Manager = models.ManyToManyField(  # pyright: ignore[reportAssignmentType]
        Collection,
        related_name="actions",
        help_text="The collections this Action belongs to",
    )
    pure = models.BooleanField(
        default=False, help_text="Is this function pure. e.g can we cache the result?"
    )
    idempotent = models.BooleanField(
        default=False, help_text="Is this function pure. e.g can we cache the result?"
    )
    kind = models.CharField(
        max_length=1000,
        help_text="The kind of this Action. e.g. is it a function or a generator?",
    )
    interfaces = models.JSONField(
        default=list, help_text="Intercae that we use to interpret the meta data"
    )
    name = models.CharField(
        max_length=1000, help_text="The cleartext name of this Action"
    )
    meta = models.JSONField(
        null=True, blank=True, help_text="Meta data about this Action"
    )

    description = models.TextField(help_text="A description for the Action")
    scope = models.CharField(
        max_length=1000,
        default="GLOBAL",
        help_text="The scope of this Action. e.g. does the data it needs or produce live only in the scope of this Action or is it global or does it bridge data?",
    )
    is_test_for = models.ManyToManyField(
        "self",
        related_name="tests",
        blank=True,
        symmetrical=False,
        help_text="The users that have pinned the position",
    )
    protocols = models.ManyToManyField(
        Protocol,
        related_name="actions",
        blank=True,
        help_text="The protocols this Action implements (e.g. Predicate)",
    )

    defined_at = models.DateTimeField(auto_created=True, auto_now_add=True)
    args = models.JSONField(default=list, help_text="Inputs for this Action")
    returns = models.JSONField(default=list, help_text="Outputs for this Action")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["hash", "organization"], name="Unique definition for org"
            )
        ]
        # The embedding healer's "any row not by the current model?" probe.
        indexes = [
            *embedding_indexes("definition"),
            GinIndex(
                fields=["stored_descriptors"],
                name="kab_def_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name}"


class StateDefinition(models.Model):
    """StateDefinitions are used to define the state that an Action can have. They are used to define the state that an Action can have. They are used to define the state that an Action can have."""

    name = models.CharField(
        max_length=1000, help_text="The cleartext name of this State"
    )
    description = models.TextField(help_text="A description for the State")
    meta = models.JSONField(
        null=True, blank=True, help_text="Meta data about this State"
    )
    interfaces = models.JSONField(
        default=list, help_text="Intercae that we use to interpret the meta data"
    )
    protocols = models.ManyToManyField(
        Protocol,
        related_name="states",
        blank=True,
        help_text="The protocols this State implements (e.g. Predicate)",
    )
    ports = models.JSONField(default=list, help_text="Inputs for this Action")
    defined_at = models.DateTimeField(auto_created=True, auto_now_add=True)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="state_definitions"
    )


class Backend(models.Model):
    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="backends"
    )
    user = models.ForeignKey(get_user_model(), on_delete=models.CASCADE)
    #: The client that declared it last: a new release of the deployer is a new client.
    client = models.ForeignKey(Client, on_delete=models.CASCADE)
    instance_id = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="What tells this installation of the deployer from others on its device",
    )
    last_heartbeat = models.DateTimeField(auto_now=True)
    kind = models.CharField(max_length=1000, default="unknown")
    name = models.CharField(max_length=1000, default="unset")


class ReleaseApproval(models.Model):
    """A user's standing approval to run one release, backed by a lok mandate.

    The approver granted a lok agent ``Mandate`` letting ``agent`` (a deployer app)
    issue mandate keys that run this release as them; kabinet keeps the pointer plus the release
    ``digest`` it was approved at. A release can be re-published under the same
    version, so the digest is re-checked on every deployment: once it drifts the
    approval is *stale* and nothing new may be deployed from it.
    """

    release = models.ForeignKey(
        Release, on_delete=models.CASCADE, related_name="approvals"
    )
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="release_approvals"
    )
    approver = models.ForeignKey(
        get_user_model(), on_delete=models.CASCADE, related_name="release_approvals"
    )
    mandate_id = models.CharField(
        max_length=1000,
        help_text="The lok mandate that lets the agent provision this release as the approver.",
    )
    agent = models.CharField(
        max_length=1000,
        help_text="Identifier of the agent app (deployer) the mandate names.",
    )
    digest = models.CharField(
        max_length=200,
        help_text="The release digest at approval time (see bridge.approvals.release_digest).",
    )
    backends = models.ManyToManyField(
        Backend,
        blank=True,
        related_name="approvals",
        help_text="Backends allowed to deploy under this approval. Empty means any backend of the organization.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class Deployment(Described):
    objects: ClassVar[models.Manager]  # Django makes it; declared for the type checker
    flavour = models.ForeignKey(
        Flavour,
        on_delete=models.CASCADE,
        related_name="deployments",
    )
    backend = models.ForeignKey(Backend, on_delete=models.CASCADE)
    approval = models.ForeignKey(
        ReleaseApproval,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="deployments",
        help_text="The approval this deployment was made under.",
    )
    pulled = models.BooleanField(default=False)
    secret_params = models.JSONField(default=dict)
    untyped_params = models.JSONField(default=dict)
    status = models.CharField(max_length=1000, default="PENDING")
    created_at = models.DateTimeField(auto_now=True)
    local_id = models.CharField(max_length=2000, default="unset")

    class Meta:
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="kab_deploy_desc_gin",
                opclasses=["jsonb_path_ops"],
            )
        ]


class Resource(models.Model):
    backend = models.ForeignKey(
        Backend, on_delete=models.CASCADE, related_name="resources"
    )
    resource_id = models.CharField(max_length=1000)
    name = models.CharField(max_length=1000, default="unset")
    qualifiers = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["backend", "resource_id"], name="Unique resource for backend "
            )
        ]


class Pod(Described):
    backend = models.ForeignKey(Backend, on_delete=models.CASCADE, related_name="pods")
    resource = models.ForeignKey(
        Resource, on_delete=models.SET_NULL, related_name="pods", null=True, blank=True
    )
    pod_id = models.CharField(max_length=1000)
    client_id = models.CharField(max_length=1000, null=True, blank=True)
    deployment = models.ForeignKey(
        Deployment,
        on_delete=models.CASCADE,
        related_name="pods",
    )
    status = models.CharField(max_length=1000, default="PENDING")

    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["backend", "pod_id"], name="Unique pod for backend "
            )
        ]
        ordering = ["-created_at"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="kab_pod_desc_gin",
                opclasses=["jsonb_path_ops"],
            )
        ]

    def latest_log_dump(self) -> "LogDump | None":
        return self.log_dumps.order_by("-created_at").first()


class LogDump(models.Model):
    pod = models.ForeignKey(
        Pod,
        on_delete=models.CASCADE,
        related_name="log_dumps",
    )
    logs = models.TextField()
    created_at = models.DateTimeField(auto_now=True)


# `from .signals import *` used to close this module. Importing signals from models is
# the old idiom and it is redundant here: `BridgeConfig.ready()` already imports
# `bridge.signals`, which is where Django expects receivers to be registered.
