# yesb

Yesb is a small build and release toolkit for applications. It gives
independent projects one repeatable path from a Docker build to Debian, RPM,
archive, optional AppImage, and other release artifacts, then publishes package
repositories, direct downloads, optional Docker images, and AUR packages when
needed.

Yesb is a command-line tool. Each application keeps its own `release.toml`,
version file, and Dockerfile, so release policy stays with the project being
released.

## Setup

Run Yesb without installing it, pinned to the version in `release.toml`:

```sh
uvx yesb@0.1.0 --help
```

`pipx install yesb==0.1.0` or `pip install --user yesb==0.1.0` work without uv.
Yesb runs outside the application's environment; do not add it to the
project's dependencies.

Create `release.toml` in the application root:

```toml
yesb = "0.1.0"

[project]
id = "myapp"
name = "My App"
description = "A short package description"
version_file = "VERSION"
maintainer = "Your Name <you@example.com>"
homepage = "https://example.com/myapp"
license = "MIT"

[build]
dockerfile = "Dockerfile"
context = "."
output_dir = "dist"
platforms = ["linux/amd64", "linux/arm64"]

[package]
binary = "myapp"

[deb]
helper_image = "docker.io/yourorg/yesb-apt-helper@sha256:<64 lowercase hex digits>"
package_name = "myapp"

[rpm]
helper_image = "docker.io/yourorg/yesb-rpm-helper@sha256:<64 lowercase hex digits>"
package_name = "myapp"

[artifacts.windows]
source = "artifacts/myapp-windows.zip"  # optional; copied into dist/ by yesb build
file = "myapp-{version}-windows.zip"

[direct]
artifacts = ["tar.amd64", "tar.arm64", "windows"]

[downloads]
from = "direct"                         # recipes download from direct

[hosting]
public_base_url = "https://packages.example.com"

[hosting.apt]                           # publish an APT repository
[hosting.rpm]                           # publish an RPM repository
```

The `yesb` line pins the tool: any other Yesb version refuses to run and prints
the `uvx` command for the pinned one. Unknown sections and keys are errors.
`yesb check` validates the manifest and required tools.

The Dockerfile must use `TARGETARCH` and accept the `VERSION` and `GIT_SHA`
build arguments. `yesb build` passes its packager as the `yesb` build context;
the packaging stage runs it and the final stage exports `/output` at its
filesystem root:

```dockerfile
FROM debian:trixie-slim AS package
RUN apt-get update && apt-get install -y --no-install-recommends python3 dpkg rpm \
    && rm -rf /var/lib/apt/lists/*
ARG TARGETARCH
WORKDIR /build
COPY --from=app /app/myapp ./
COPY --from=yesb / /yesb/
RUN python3 /yesb/package.py

FROM scratch
COPY --from=package /output/ /
```

`package.py` reads a `package-spec.json` that `yesb build` resolves from
`release.toml`; it needs only `python3`, `dpkg-deb`, `rpmbuild`, and `tar`.

Build from the application root:

```sh
yesb build
```

Artifacts and SHA-256 checksum files are written to `dist/` by default.

Every release file has an ID. Packages Yesb builds have fixed IDs per
architecture: `deb.amd64`, `rpm.amd64`, `tar.amd64`, `appimage.amd64`, and the
same with `arm64`. Declare other files once as `[artifacts.<id>]`; `yesb build`
copies those with a `source` into `dist/`. Without a `source`, the project's
own build step must write the file into `dist/` before publishing.

`yesb build` produces only what is used: every `.deb` when `[deb]` exists,
every `.rpm` when `[rpm]` exists, and archives and AppImages that a destination
or recipe references. It runs Docker only when it builds packages. AppImage
builds receive `INCLUDE_APPIMAGE=1` and need the AppImage tools and runtime.

Lint the built packages and AUR recipes:

```sh
yesb lint
```

`yesb lint` runs lintian, rpmlint, and namcap in the pinned helper images and
fails on any error or warning that `[[package.lint.overrides]]` does not accept
with a reason.

Destinations select files by ID; `[direct].artifacts` lists what direct
uploads. AUR and Homebrew recipes download from `[downloads].from`, and
`yesb check` fails when a recipe needs a file that destination does not
publish. Each target is independent: configure only the ones the project uses.

## Publish

```sh
yesb --env FILE plan TARGET...        # direct apt rpm docker aur homebrew
yesb --env FILE plan --all            # every configured target
yesb --env FILE publish --all
```

`plan` reads what is already published and prints what `publish` would change.
It writes nothing remotely. `publish` takes each target's lock, plans it again,
prints the plan, and applies it without prompting.

```text
apt
  + apt/pool/main/m/myapp/myapp_1.2.4_amd64.deb
  ~ apt/dists/stable/InRelease
  - apt/pool/main/m/myapp/myapp_1.2.3_amd64.deb
aur
  ~ myapp-bin 1.2.3 -> 1.2.4
```

`+` adds, `~` replaces, `-` deletes, and `!` blocks publishing. `-v` also lists
unchanged objects (`=`). `plan` exits 0 when nothing would change, 2 when
something would, and 1 on a blocker or error. A target that is already
published plans no changes, so rerunning `publish --all` after a failure
resumes at the first incomplete target.

Targets run in the order above, so direct downloads exist before the AUR and
Homebrew recipes that reference them. Naming no target and omitting `--all` is
an error. `--env FILE` loads `KEY=VALUE` lines; variables already set win.
`yesb -C DIR` runs against another project directory.

`direct` uploads every declared artifact under `release_prefix`, regardless of
operating system or file type, with a `.sha256` beside it. Published files are
immutable: an existing file is kept when its published checksum matches, and
blocks the plan when it differs.

### Docker image

Docker image publishing is optional and independent of the package and archive
release flows. The project owns the runtime Dockerfile; yesb only builds it
with Buildx and pushes the configured version tag. Docker credentials must be
configured separately with `docker login` or a credential helper.

```toml
[docker]
image = "docker.io/yourorg/myapp"
dockerfile = "Dockerfile.runtime"
context = "."
platforms = ["linux/amd64", "linux/arm64"]
publish_latest = false

[docker.args]
EXAMPLE = "value"
```

The image is published as `yourorg/myapp:<version>`. Set
`publish_latest = true` to also move the `latest` tag to this release. Use
`target` when the runtime image is a named stage in a shared Dockerfile.

`yesb plan docker` shows the tags to push; an existing version tag is kept.

### Homebrew tap

Homebrew support is optional and independent of direct artifact publishing.
Configure a self-maintained tap and reference macOS CLI archives from the
generic release artifact list:

```toml
[homebrew]
tap = "yourorg/tap"
remote = "git@github.com:yourorg/homebrew-tap.git"
branch = "main"
formula = "myapp"
binary = "myapp"

[[homebrew.assets]]
source = "share/man/man1/myapp.1"
destination = "man1"

[homebrew.archives]                    # artifact IDs; or { universal = ID }
x86_64 = "macos.amd64"
arm64 = "macos.arm64"
```

Archive URLs come from `[downloads].from`, which must publish both IDs.

Publish the formula with `yesb publish homebrew`. Optional `[[homebrew.assets]]` entries install additional files from the archive
using standard Homebrew installation methods such as `man1`, `share`, or
`include`. This updates and pushes the tap repository only; it does not upload
artifacts.
Users can install the formula with `brew install yourorg/tap/myapp`.

To install-test the current release from a local repository:

```sh
yesb serve apt                         # or rpm; serves on port 8080
```

### AUR package alternatives

Use the unsuffixed package for source builds of a tagged stable release:

```sh
yay -S myapp
```

Offer `myapp-bin` for the prebuilt release and `myapp-git` for the latest
development source. Keep these distinct, following the
[AUR submission guidelines](https://wiki.archlinux.org/title/AUR_submission_guidelines).
`provides` satisfies dependencies; it does not redirect explicit install commands.

`yesb publish aur` publishes every configured variant and skips recipes that
have not changed. Set `[aur].source_pkgbuild` to a project-owned stable recipe. It must pin the
release tag (for example `#tag=v${pkgver}`), omit a moving `pkgver()` function,
and use the canonical `[aur].package_name` (default: project ID). Yesb updates
the static `pkgver` for each release without rewriting the recipe's build steps.
`[aur].git_pkgbuild` adds the development recipe and `[aur].binary = true` the
generated binary recipe, which downloads `tar.amd64` and `tar.arm64` from
`[downloads].from`. AUR publishing uploads nothing.

Generated binary recipes declare `provides=("myapp=${pkgver}")` and
`conflicts=('myapp')`, using `[project].id` as the base name. Set
`[aur].package_name` when the canonical package name differs from that ID.
The base package does not need to provide or conflict with itself.

Project-owned `-git` PKGBUILDs must declare the same relationships, using
double quotes around `myapp=${pkgver}` so makepkg expands the version. Yesb
checks the evaluated `.SRCINFO` before committing or pushing an AUR recipe;
missing or stale relationships fail with an instruction to update the source
PKGBUILD. It does not rewrite project-owned declarations.

Optional `[aur].provides` and `[aur].conflicts` arrays replace the defaults
for both variants. `{version}` expands to the published version; empty arrays
disable the respective requirement for intentional exceptions. For example:

```toml
[aur]
package_name = "myapp"
provides = ["myapp={version}", "other-interface"]
conflicts = ["myapp", "old-app"]
```

### APT and RPM helpers

`[hosting.apt]` and `[hosting.rpm]` turn on the `apt` and `rpm` publish
targets. Each needs its package section and helper image: configure
`[deb].helper_image` and `[rpm].helper_image` with published image
references pinned by SHA-256 digest. APT runs only its Debian helper; RPM runs
only its Fedora helper. `yesb lint` runs lintian and rpmlint in the same
helpers. Builds, direct uploads, Homebrew and Docker-image publication do not
require these settings. Existing manifests must add the
corresponding image reference before using these publishers; host-tool fallback
is not used. No helper images are published automatically.

Build the runtime images locally from the Yesb directory:

```sh
docker buildx build --load -f docker/apt-helper.Dockerfile -t yesb-apt-helper:local .
docker buildx build --load -f docker/rpm-helper.Dockerfile -t yesb-rpm-helper:local .
```

The Dockerfiles pin their official Debian/Fedora bases. They include only runtime
code and tools; tests and project files are excluded. Maintainers publish AMD64
and ARM64 variants under one multi-platform image, then consumers record the
manifest digest. Updating a digest is an explicit tooling upgrade. Projects may
optionally use these images for their own packaging commands with an overridden
entrypoint; `yesb build` and the project's Dockerfile contract are unchanged.

Helpers run on the Docker host's native architecture, not the package target's.
An AMD64 helper can prepare indexes for ARM64 packages. Each invocation mounts
only staged packages/metadata read-only and a temporary output directory writable.
It uses the caller's UID/GID, a read-only root filesystem, dropped capabilities,
no network, no agent mounts, and no publishing credentials. The Docker daemon
must have access to these local staging paths. Linux has been integration-tested;
Docker Desktop hosts require validation of file sharing and host GPG/pinentry.

`GPG_KEY_ID` selects an existing host private key. `GPG_PASSPHRASE`, when supplied,
is sent to host GPG through stdin; otherwise normal agent/pinentry behavior applies.
APT's Release and RPM's repomd.xml are signed and verified on the host. RPM package
signing runs `rpmsign` inside Fedora: its signing adapter relays bounded requests
over a versioned stdin/stdout protocol to host GPG. An internal Unix socket joins
the adapter to its container runner; no host socket or network service is exposed.
Only the invocation's selected key can be used, with at most four detached
signature requests per package and a 16 MiB limit on each request. Unknown protocol
versions, missing output, failed signing, invalid package signatures, and helper
timeouts stop publication. Cancellation stops the helper and discards staging.

The host authorizes only the exact headers read from the selected RPM inputs.
It independently checks that returned RPM headers and payloads are unchanged and
verifies package signatures with the selected host key. The envelope reader
accepts immutable RPM v4/v6 headers; unsupported layouts fail closed. APT payload
bytes must match their inputs. Repository output is restricted to the selected
packages and expected metadata, with checksum and final upload-manifest checks.
Repository paths must be portable relative paths; APT suite and component each
use one path component. Protocol reads and writes share a ten-minute deadline.
Pinned images remain trusted build tools, not a replacement for reviewing package
contents and repository metadata.

### AUR metadata helper

`yesb publish aur` requires `[aur].srcinfo_helper_image`, a Docker/OCI image
pinned by a full SHA-256 digest. Yesb then runs only `makepkg --printsrcinfo` in that image; cloning,
Git commits, AUR pushes, and R2 uploads remain on the host.

The helper runs without network access, with a read-only checkout mount, a
writable in-container tmpfs, dropped capabilities, and a non-root UID. Do not
mount SSH keys, agent sockets, cloud credentials, or the Docker socket into
the helper. `docker/aur-helper.Dockerfile` provides a minimal image recipe; build it
from a digest-pinned `archlinux:base-devel` image and record the pushed image's
full digest in each project's `release.toml`.

APT and RPM publication keeps only the latest package version for the project
being released. Shared packages from other projects remain available, while
existing immutable package objects are skipped instead of reuploaded. RPM
updates download only `repomd.xml` and its primary, filelists and other XML
indexes. `createrepo_c` reuses their package metadata with an explicit package
list and `--skip-stat`; unchanged RPM payloads remain in R2. Missing, corrupt
or incomplete indexes fail before upload, rather than dropping shared packages.
Indexes and signatures are regenerated for every release. Publishing a version whose
package object already exists is rejected, and a permanent publication marker
prevents republishing a retired version; bump the version to publish again.
Versioned release artifacts are immutable; repository indexes, signatures and
public keys may refresh, and repository lock objects coordinate publishers.

## Requirements

The host need not run Ubuntu or Debian. Builds run in the project's Dockerfile
through Buildx; its Linux base image and packaging tools are independent of the
host distribution. Publisher orchestration runs on the host. Distro-specific repository tools run
in the selected helper image; install no Debian, Fedora or Arch packaging tools
on the host.

- Python 3.11 or newer
- Docker with Buildx configured for every requested platform; install
  QEMU/binfmt explicitly when the builder needs cross-platform emulation
- `uv` (for `uvx`) or `pipx`/`pip` to install Yesb
- APT publishing: Docker and host `gpg` when signing
- RPM publishing: Docker and host `gpg` when signing; RPM tools run in Fedora
- AUR publishing: Docker, `git`, `ssh`, an authenticated AUR account, and host
  signing tools if required by Git configuration
- Homebrew publishing: `git` and credentials for the configured tap remote
- Docker publishing: Docker with Buildx and credentials for the configured
  registry
- Package container: `dpkg-deb`, `rpmbuild`, and `tar`; AppImage builds also
  need `ldd`, `glib-compile-schemas`, `mksquashfs`, and an AppImage runtime

## Environment

R2 uploads require:

```text
AWS_ACCESS_KEY_ID
AWS_SECRET_ACCESS_KEY
AWS_ENDPOINT_URL
AWS_BUCKET
```

Set `GPG_KEY_ID` to sign APT and RPM repositories. Set `GPG_PASSPHRASE` only
when that key requires one. Production repository uploads require signing
unless `--allow-unsigned` is passed explicitly. `R2_REGION` is optional and
defaults to `auto`.

`yesb cache purge HOSTNAME` and `yesb cache ttl` require `CF_API_TOKEN` and
`CF_ZONE_ID`. `yesb cache ttl --set` also requires `CF_BROWSER_TTL` and
`CF_EDGE_TTL`.

## Agent skill

Install the Yesb skill for supported coding agents with:

```sh
npx skills add toxdes/yesb
```

## License

MIT
