import datetime
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rekuest_core import enums as rkenums
from rekuest_core.inputs.models import (
    AgentDependencyInputModel,
    AssetInputModel,
    BlokDemoInputModel,
    BlokImplementationInputModel,
    ImplementationInputModel,
    LockImplementationInputModel,
    StateImplementationInputModel,
    check_blok_declarations,
    check_blok_target,
)

from .capabilities import STATED_SINCE, CapabilityModel
from .selectors import Selector


class RequirementInputModel(BaseModel):
    key: str
    service: str
    """ The service is the service that will be used to fill the key, it will be used to find the correct instance. It needs to fullfill
    the reverse domain naming scheme"""
    optional: bool = False
    """ The optional flag indicates if the requirement is optional or not. Users should be able to use the client even if the requirement is not met. """
    description: str | None = None
    """ The description is a human readable description of the requirement. Will be show to the user when asking for the requirement."""
    version: str | None = None
    """ The versions of the service the app was written for, as a specifier ('>=12.1,<14'). Advisory. """


# Selectors have ONE model set for input, storage and output — see
# bridge/repo/selectors.py. The alias below keeps the historic name the rest
# of this module uses.
SelectorInputModel = Selector


class ManifestInputModel(BaseModel):
    identifier: str
    version: str
    author: str = "unknown"
    logo: str | None = None
    scopes: list[str] = Field(default_factory=list)
    """ The requirements are a list of requirements that the client needs to run on (e.g. needs GPU)"""
    entrypoint: str | None = None
    """The entrypoint the image starts the app with; None means the default, 'app'."""

    def to_console_string(self) -> str:
        return f"📦 {self.identifier} ({self.version}) by {self.author}"

    model_config = ConfigDict(validate_assignment=True)


class InspectedAssetModel(AssetInputModel):
    """A file the app brings, as its image holds it (arkitekt-spec's ``InspectedAsset``)."""

    path: str | None = Field(
        default=None,
        description="Where the file is, relative to the app's directory. Absent for a file the image does not hold: that one names a `source`.",
    )


class SettingInputModel(BaseModel):
    """A value the app needs at run time (an API key), set by the user in Lok."""

    key: str
    kind: str | None = None
    description: str | None = None
    secret: bool = False
    optional: bool = False
    default: str | None = None


class InspectionInputModel(BaseModel):
    spec_version: str
    """The arkitekt-spec the image wrote this with, which may be older than the release's."""
    size: int | None = None
    locks: list[LockImplementationInputModel] = Field(alias="locks")
    implementations: list[ImplementationInputModel] = Field(alias="implementations")
    states: list[StateImplementationInputModel] = Field(alias="states")
    bloks: list[BlokImplementationInputModel] = Field(
        default_factory=list, alias="bloks"
    )
    assets: list[InspectedAssetModel] = Field(
        default_factory=list,
        description="The files the app brings: models and images its bloks call by name.",
    )
    requirements: list[RequirementInputModel]
    settings: list[SettingInputModel] = Field(default_factory=list)


class DockerImageModel(BaseModel):
    image_string: str = Field(alias="imageString")
    build_at: datetime.datetime | None = Field(alias="buildAt")

    model_config = ConfigDict(validate_by_name=True)

    @field_validator("build_at")
    @classmethod
    def _ensure_timezone_aware(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        """Treat tz-naive build timestamps as UTC so Django (USE_TZ=True) accepts them."""
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=datetime.UTC)
        return value


_CAMEL = re.compile(r"(?<!^)(?=[A-Z])")


def _snake_case_keys(value: object) -> object:
    """Recursively rename camelCase dict keys to snake_case (values untouched)."""
    if isinstance(value, dict):
        return {
            _CAMEL.sub("_", key).lower()
            if isinstance(key, str)
            else key: _snake_case_keys(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_snake_case_keys(item) for item in value]
    return value


class AppImageInputModel(BaseModel):
    """A deployment is a Release of a Build.
    It contains the build_id, the manifest, the builder, the definitions, the image and the deployed_at timestamp.



    """

    flavour_name: str | None = Field(default=None, alias="flavourName")
    manifest: ManifestInputModel
    selectors: list[SelectorInputModel]
    # None: whoever wrote it could not say.
    capabilities: list[CapabilityModel] | None = None
    app_image_id: str = Field(alias="appImageId")
    inspection: InspectionInputModel
    image: DockerImageModel

    model_config = ConfigDict(validate_by_name=True)

    @field_validator("inspection", mode="before")
    @classmethod
    def _snake_case_inspection(cls, value: object) -> object:
        """Config files write the inspection in camelCase (``isTestFor``).

        ``rekuest_core`` models read snake_case, so the camelCase variants are renamed before
        validation. Data
        arriving through GraphQL is already snake_case; renaming is a no-op there.
        """
        return _snake_case_keys(value)

    @field_validator("selectors", mode="before")
    @classmethod
    def _coerce_selectors(cls, value: object) -> object:
        """Normalise selectors to dicts so the discriminated union can resolve them.

        ``AppImageInput.to_pydantic()`` already yields the correct member models
        (kante's merged ``SelectorInput`` dispatches by ``kind``), but selectors
        also arrive from config files and older callers as dicts or foreign
        model instances; pydantic will not coerce a model instance into a
        different union member, but it will coerce a dict (matched on ``kind``).
        """
        if not isinstance(value, (list, tuple)):
            return value
        normalised = []
        for selector in value:
            if isinstance(selector, BaseModel):
                selector = selector.model_dump(exclude_none=True)
            normalised.append(selector)
        return normalised


class KabinetConfigFile(BaseModel):
    """The ConfigFile is a pydantic model that represents the deployments.yaml file


    Parameters
    ----------
    BaseModel : _type_
        _description_
    """

    spec_version: str
    app_images: list[AppImageInputModel] = []
    latest_app_image: str | None = None


class ReleaseFlavourModel(BaseModel):
    """One flavour of a release descriptor: an image named by digest, and where it may run."""

    name: str
    description: str | None = None
    image: str
    platforms: list[str] = Field(default_factory=list)
    selectors: list[SelectorInputModel] = Field(default_factory=list)
    capabilities: list[CapabilityModel] | None = None
    inspection: InspectionInputModel
    built_at: datetime.datetime | None = None

    @field_validator("image")
    @classmethod
    def _pinned(cls, value: str) -> str:
        if "@sha256:" not in value:
            raise ValueError(
                f"A flavour's image is named by digest, and '{value}' is not."
            )
        return value

    @field_validator("inspection", mode="before")
    @classmethod
    def _snake_case_inspection(cls, value: object) -> object:
        """Descriptors write the inspection in camelCase, as `deployments.yaml` did."""
        return _snake_case_keys(value)

    def to_app_image(self, manifest: ManifestInputModel) -> AppImageInputModel:
        """The app image this flavour is, in the shape the catalogue is written from."""
        return AppImageInputModel(
            flavourName=self.name,
            manifest=manifest,
            selectors=self.selectors,
            capabilities=self.capabilities,
            # The digest is the one thing that names this build and nothing else.
            appImageId=self.image.rsplit("@sha256:", 1)[1],
            inspection=self.inspection,
            image=DockerImageModel(image_string=self.image, build_at=self.built_at),
        )


class ReleaseDescriptorModel(BaseModel):
    """A release as its registry repository carries it (the format is arkitekt-spec's ``release``).

    Unknown keys are ignored, so a newer producer can add a field. ``spec_version`` names the
    arkitekt-spec that wrote it, and :func:`parse_release` picks the model that reads it.
    """

    spec_version: str
    manifest: ManifestInputModel
    channel: str | None = None
    revision: str | None = None
    source: str | None = None
    flavours: list[ReleaseFlavourModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _none_named_is_none_needed(self) -> "ReleaseDescriptorModel":
        """The key is left out when a flavour needs none: by a spec that knows them, that is said."""
        numbers = tuple(int(part) for part in re.findall(r"\d+", self.spec_version)[:2])
        if numbers >= STATED_SINCE:
            for flavour in self.flavours:
                if flavour.capabilities is None:
                    flavour.capabilities = []
        return self


#: What reads a release: the lowest major of arkitekt-spec a model reads, lowest first. A format
#: this model cannot read gets its own entry. A newer major than any here is read by the last one:
#: most of the spec's majors change its Python API and not this format.
RELEASE_PARSERS: list[tuple[int, type[ReleaseDescriptorModel]]] = [
    (0, ReleaseDescriptorModel)
]


class UnversionedRelease(ValueError):
    """A release from before releases named their spec, which no kabinet will learn to read."""


def _spec_major(version: object) -> int:
    """The major of the spec that wrote a release."""
    if version is None or version == 1:
        raise UnversionedRelease(
            "A release that names no spec version is refused: release it again on a current arkitekt."
        )
    match = re.match(r"(\d+)(?:[.+]|$)", version) if isinstance(version, str) else None
    if match is None:
        raise ValueError(
            f"A release names {version!r} as its spec version, which is not a version."
        )
    return int(match.group(1))


def parse_release(body: bytes) -> ReleaseDescriptorModel:
    """Read a release descriptor with the model for the spec that wrote it."""
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError(
            f"A release descriptor is a mapping of keys, not a {type(data).__name__}."
        )
    major = _spec_major(data.get("spec_version"))
    for flavour in data.get("flavours", []):
        # The image wrote this one, so it can be older than the release naming it.
        _spec_major((flavour.get("inspection") or {}).get("spec_version"))
    parser = next(model for floor, model in reversed(RELEASE_PARSERS) if floor <= major)
    return parser.model_validate_json(body)


#: A blok key: what a blok is found by across scans, and part of its `origin`.
BLOK_KEY = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,99}$")


class RepoBlokDeclarationModel(BaseModel):
    """One blok of a repository's ``.arkitekt/bloks.yaml``.

    Its BSX is either in a file of the repository (``source``, a path from the repository's
    root) or written inline (``bsx``), one ``<Blok kind="custom" context="panel|scene">`` whose
    ``<local>``, ``<query>`` and ``<subscription>`` nodes declare what it owns. Only panels and
    scenes are published this way: a logo belongs to an app.
    """

    key: str = Field(
        description="Unique in the repository; the blok's identity across scans."
    )
    name: str = Field(
        min_length=1,
        max_length=1000,
        description="The name it is installed under in rekuest.",
    )
    description: str | None = None
    context: rkenums.ComponentContext = Field(
        default=rkenums.ComponentContext.PANEL,
        description="What draws it, as its `<Blok context=...>` says: PANEL or SCENE.",
    )
    source: str | None = Field(
        default=None, description="A path in the repository to the blok's BSX."
    )
    bsx: str | None = Field(
        default=None, description="The blok's BSX (blok language v2), inline."
    )
    vocab: Literal[2] = Field(
        description="The blok language version the blok speaks; 2 is the only one."
    )
    catalogs: list[str] = Field(
        default_factory=list,
        description="The catalogs it needs, as name@version ('ui@1').",
    )
    module: str | None = Field(
        default=None,
        max_length=1000,
        description="The module (an app's own UI extras, registered in rekuest) it renders against besides its catalogs; the Orkestrator's when absent.",
    )
    demo: BlokDemoInputModel | None = Field(
        default=None, description="What a preview renders it with."
    )
    dependencies: list[AgentDependencyInputModel] = Field(default_factory=list)
    for_model: str | None = None
    for_node: str | None = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("key")
    @classmethod
    def _key(cls, value: str) -> str:
        if not BLOK_KEY.fullmatch(value):
            raise ValueError(
                f"'{value}' is not a blok key: lowercase letters, digits, '.', '_' and '-', starting with a letter or digit."
            )
        return value

    @field_validator("source")
    @classmethod
    def _path(cls, value: str | None) -> str | None:
        if value is None:
            return value
        path = value.strip()
        path = path[2:] if path.startswith("./") else path
        if not path or path.startswith("/") or ".." in path.split("/") or "\\" in path:
            raise ValueError(f"'{value}' is not a path inside the repository.")
        return path

    @model_validator(mode="after")
    def _one_source(self) -> "RepoBlokDeclarationModel":
        if (self.source is None) == (self.bsx is None):
            raise ValueError(
                "A blok names exactly one of `source` (a file) and `bsx` (inline)."
            )
        if self.context not in (
            rkenums.ComponentContext.PANEL,
            rkenums.ComponentContext.SCENE,
        ):
            raise ValueError(
                f"A repository publishes panels (PANEL) and scenes (SCENE), not {self.context.value} bloks."
            )
        check_blok_target(self.context, self.for_model, self.for_node)
        check_blok_declarations(
            catalogs=self.catalogs,
            dependency_keys={dependency.key for dependency in self.dependencies},
            demo=self.demo,
        )
        return self

    def declared(self) -> dict:
        """What it declares beside its tree, as a blok stores it (snake_case, nothing unset)."""
        return {
            "vocab": self.vocab,
            "catalogs": self.catalogs,
            "module": self.module,
            "demo": self.demo.model_dump(mode="json", exclude_none=True)
            if self.demo is not None
            else {},
        }


class BlokFileModel(BaseModel):
    """A repository's ``.arkitekt/bloks.yaml``: the bloks it publishes on their own."""

    spec_version: Literal[1] = 1
    bloks: list[RepoBlokDeclarationModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_keys(self) -> "BlokFileModel":
        seen: set[str] = set()
        for blok in self.bloks:
            if blok.key in seen:
                raise ValueError(f"The key '{blok.key}' is used by more than one blok.")
            seen.add(blok.key)
        return self


class RepoBlokModel(BaseModel):
    """A declared blok with its BSX read: what a scan writes as a ``RepoBlok``."""

    declaration: RepoBlokDeclarationModel
    source: str
