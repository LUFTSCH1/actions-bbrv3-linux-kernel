"""JSON contracts between release jobs. Each stage adds its own evidence."""

from typing import Literal, NotRequired, TypeAlias, TypedDict

Arch: TypeAlias = Literal["x86_64", "aarch64"]
PackageFormat: TypeAlias = Literal["deb", "rpm", "apk"]


class Inputs(TypedDict):
    linux: str
    google: dict[str, str]
    recipe: str


class Plan(Inputs):
    identity: str
    version: str
    serial: int
    abi: str
    tag: str


class Checkout(TypedDict):
    commit: str
    object_format: str


class LLVM(TypedDict):
    ubuntu: str
    version: str
    commit: str
    # One source for the entire matrix, either two signed archives or one APT revision.
    sha256: NotRequired[dict[Arch, str]]
    package: NotRequired[str]


class BuildPlan(Plan, Checkout):
    llvm: LLVM


class BBR(TypedDict):
    name: str
    file: str


class SourceManifest(BuildPlan):
    linux_signer: str
    source_sha256: dict[str, str]
    google_tip: str
    google_base: str
    port: str | None
    bbr: BBR


class Toolchain(TypedDict):
    clang: str
    lld: str
    optimization: str
    lto: str
    network_cflags: dict[str, str]


# The JSON keys are compiler flags, not Python identifiers.
NetworkSizes = TypedDict(
    "NetworkSizes", {"-Os": dict[str, int], "-O2": dict[str, int], "delta": int}
)


class NvidiaModules(TypedDict):
    version: str
    commit: str
    payload_bytes: int


class AmdgpuModules(TypedDict):
    module_count: int
    payload_bytes: int
    shared_drm_bytes: int


class BuildResult(TypedDict):
    arch: Arch
    format: PackageFormat
    identity: str
    abi: str
    source_sha256: dict[str, str]
    unsigned_sha256: dict[str, str]
    toolchain: Toolchain
    ram_mib: int
    boot_memory_kib: dict[str, int]
    qemu64_memory_kib: NotRequired[dict[str, int]]
    network_text_bytes: NotRequired[NetworkSizes]
    nvidia: NotRequired[NvidiaModules]
    amdgpu: NotRequired[AmdgpuModules]
    sections_bytes: dict[str, int]
    payload_bytes: int
    image_bytes: int


class PackagedBuild(BuildResult):
    packages: dict[str, str]


class RepositoryManifest(SourceManifest):
    builds: list[PackagedBuild]


class ReleaseManifest(RepositoryManifest):
    fingerprint: str
    keys: dict[str, str]
    repository_sha256: dict[str, str]
