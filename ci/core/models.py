"""JSON contracts between release jobs. Each stage adds its own evidence."""

from typing import Literal, NotRequired, TypeAlias, TypedDict

# These are the supported matrix axes. TypedDict describes the serialized fields to mypy. Validate
# external values again at every artifact boundary.
# https://docs.python.org/3.11/library/typing.html#typing.Literal
# https://docs.python.org/3.11/library/typing.html#typing.TypedDict
Arch: TypeAlias = Literal["x86_64", "aarch64"]
PackageFormat: TypeAlias = Literal["deb", "rpm", "apk"]


# Keep the fields hashed for rebuild decisions separate from volatile run metadata. Canonical JSON
# of these inputs identifies a recipe.
# https://docs.python.org/3.11/library/typing.html#typing.TypedDict
# https://docs.python.org/3.11/library/json.html#json.dumps
class Inputs(TypedDict):
    linux: str
    google: dict[str, str]
    recipe: str


# Separate the content identity from per-build serials and checkout provenance. Only inputs to the
# former suppress a repeat publication.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idoutputs
class Plan(Inputs):
    identity: str
    version: str
    serial: int
    abi: str
    tag: str


# Pair a complete project object ID with its storage format. Linux and the build project can use
# different Git formats.
# https://git-scm.com/docs/git-rev-parse.html#Documentation/git-rev-parse.txt---show-object-formatstorageinputoutputcompat
class Checkout(TypedDict):
    commit: str
    object_format: str


# Optional keys can be absent in JSON. ci.upstream.llvm.validate enforces that exactly one provider is
# present.
# https://docs.python.org/3.11/library/typing.html#typing.NotRequired
class LLVM(TypedDict):
    ubuntu: str
    version: str
    commit: str
    # One source for the entire matrix, either two signed archives or one APT revision.
    sha256: NotRequired[dict[Arch, str]]
    package: NotRequired[str]


# Carry the exact checkout and LLVM revision in the job output so every worker sees one plan.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idoutputs
class BuildPlan(Plan, Checkout):
    llvm: LLVM


# Record the effective registration separately from the upstream commit and the actual patch
# bytes.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
class BBR(TypedDict):
    name: str
    file: str


# Save both sides of the selected Git range as well as the signer and content hashes so consumers
# can verify the source bundle independently.
# https://www.kernel.org/category/signatures.html#using-gnupg-to-verify-kernel-signatures
# https://git-scm.com/docs/git-merge-base.html#_description
class SourceManifest(BuildPlan):
    linux_signer: str
    source_sha256: dict[str, str]
    google_tip: str
    google_base: str
    port: str | None
    bbr: BBR


# Retain compiler, flags and per-object measurements with their units so build comparisons have a
# reproducible baseline.
# https://docs.kernel.org/kbuild/kbuild.html#kbuild-build-timestamp
# https://docs.kernel.org/kbuild/makefiles.html#compilation-flags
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


# Record the externally versioned NVIDIA build separately from the kernel ABI and measure only its
# packaged payload.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
class NvidiaModules(TypedDict):
    version: str
    commit: str
    payload_bytes: int


# Record the shared DRM core once outside the per-driver byte count. It can be present with either
# compute package.
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/Kconfig#L8-L15
class AmdgpuModules(TypedDict):
    module_count: int
    payload_bytes: int
    shared_drm_bytes: int


# Each job reports its own ABI, inputs, measurements and unsigned payloads. Compute and fallback
# CPU checks are conditional on target support.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
class BuildResult(TypedDict):
    arch: Arch
    format: PackageFormat
    identity: str
    abi: str
    source_sha256: dict[str, str]
    unsigned_sha256: dict[str, str]
    modules_sha256: str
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


# RPM signing changes package bytes. Store final package and repository digests separately from
# the builder's unsigned measurements.
# https://rpm.org/docs/6.1.x/man/rpmsign.1#DESCRIPTION
class PackagedBuild(BuildResult):
    packages: dict[str, str]


# Attach results only after collection of all native build combinations for this source plan.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
class RepositoryManifest(SourceManifest):
    builds: list[PackagedBuild]


# Pages needs the public key information before its own checksum can enter the manifest.
# Keep the same fields in the signed JSON used later to render the release notes.
# https://docs.python.org/3.11/library/typing.html#typing.TypedDict
class SigningIdentity(TypedDict):
    fingerprint: str
    keys: dict[str, str]
    gpg_expires: int


# Bind the public signing identity and repository indexes to the same release.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
# https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label
class ReleaseManifest(RepositoryManifest, SigningIdentity):
    repository_sha256: dict[str, str]
