# `release.toml` reference

The first line pins the yesb version; yesb refuses to run under any other
version:

```toml
yesb = "0.1.0"
```

Unknown sections and keys are errors. Paths are relative to the directory containing `release.toml` and must remain
inside that project directory. Package asset destinations are absolute paths
inside the package and must not contain `..`.

## Project

`[project]` requires `id` and `version_file`.

```toml
[project]
id = "myapp"
name = "My App"
description = "A short package description"
version_file = "VERSION"
maintainer = "Your Name <you@example.com>"
homepage = "https://example.com/myapp"
repository = "https://github.com/example/myapp"
license = "MIT"
license_file = "LICENSE"         # license text for the deb copyright file
long_description = """
Paragraphs that describe the package.

Blank lines separate paragraphs."""
```

`description`, `maintainer`, and `license` are required when `[deb]` or
`[rpm]` is present. Package and AUR metadata use `homepage`, falling back to
`repository`. Without `long_description`, deb packages carry only the
`description` synopsis and RPM packages repeat it.

Debs ship `/usr/share/doc/<package>/copyright` and `changelog.gz`; RPMs carry
a `%changelog`. Each changelog has one entry for the release, dated from
`SOURCE_DATE_EPOCH`, else the last commit. Man and info pages are compressed
with `gzip -9n`.

Builds are reproducible: every packaged file and directory carries that same
time, and directories are mode `0755`. One commit builds identical debs,
RPMs, and archives.

## Build

```toml
[build]
dockerfile = "Dockerfile"       # default
context = "."                   # default
output_dir = "dist"             # default
platforms = ["linux/amd64"]     # default

[build.args]
EXAMPLE = "value"
```

Yesb always supplies default `VERSION` and `GIT_SHA` build arguments unless
they are explicitly set in `[build.args]`. It supplies `INCLUDE_APPIMAGE=1`
when a destination references an `appimage.*` ID.

## Docker images

Docker image publishing is optional and independent of `yesb build` and the
other publish targets. Configure the project's runtime image separately:

```toml
[docker]
image = "docker.io/yourorg/myapp"       # no tag or digest
dockerfile = "Dockerfile.runtime"       # default
context = "."                           # default
platforms = ["linux/amd64", "linux/arm64"]
target = "runtime"                      # optional named stage
publish_latest = false                   # default

[docker.args]
EXAMPLE = "value"
```

The publisher always pushes `<image>:<project version>`. When
`publish_latest = true`, it also pushes `<image>:latest`, moving that mutable
alias to the current release. Registry credentials are not stored in the
manifest and must already be configured with Docker. Run
`yesb plan docker` to show the tags without publishing.

The runtime Dockerfile and its contents remain project-specific. This section
does not change the packaging Dockerfile used by `yesb build`.

## Artifacts

Every release file has an ID. Built packages have fixed IDs, one per platform
in `[build].platforms`:

| ID | File | Built when |
|---|---|---|
| `deb.<arch>` | `<deb.package_name>_<version>_<arch>.deb` | `[deb]` exists |
| `rpm.<arch>` | `<rpm.package_name>-<version>-<release>.<rpm arch>.rpm` | `[rpm]` exists |
| `tar.<arch>` | `<project.id>_<version>_<arch>.tar.gz` | an ID list or recipe references it |
| `appimage.<arch>` | `<project.id>-<version>-<arch>.AppImage` | an ID list references it |

`<arch>` is `amd64` or `arm64`. Declare any other file once:

```toml
[artifacts.windows]
file = "myapp-{version}-windows.zip"         # may contain {version}
source = "artifacts/myapp-windows.zip"       # optional; yesb build copies it
```

IDs use lowercase letters, digits, `.`, `_`, and `-`; IDs starting with `deb`,
`rpm`, `tar`, or `appimage` are reserved. Without `source`, the project's own
build step must write `file` into the build output.

```toml
[direct]
artifacts = ["tar.amd64", "tar.arm64", "windows"]

[downloads]
from = "direct"
```

`yesb publish direct` uploads the listed IDs below `[hosting].release_prefix`,
each with a `.sha256` file. `[downloads].from` names the destination that AUR
and Homebrew recipes download from; `direct` requires
`hosting.public_base_url`. Recipes may only download IDs that destination
publishes.

## Package contents

```toml
[package]
binary = "myapp"                # defaults to project.id

[[package.assets]]
source = "packaging/myapp.desktop"
dest = "/usr/share/applications/myapp.desktop"
mode = 0o644                    # default
formats = ["deb", "rpm"]        # default: deb, rpm, tar

[[package.assets]]
source = "share"                # a directory is copied file by file
dest = "/usr/share/myapp"

[package.appimage]
icon = "packaging/myapp.png"
desktop = "packaging/myapp.desktop"
```

Each asset requires `source` and `dest`. `source` is relative to the
packaging root (`/build`). A directory source installs every file below it
with `mode`; its directories get mode `0755` and belong to the RPM package.

Files installed under `/etc` are configuration files: deb `conffiles` and RPM
`%config(noreplace)`. Upgrades keep local edits. RPM marks files under
`/usr/share/licenses` as `%license` and under `/usr/share/doc` as `%doc`.

Packaged files are owned by `root:root`. To run a service as its own user,
ship a `sysusers.d` file to `/usr/lib/sysusers.d/` and a `tmpfiles.d` file
that creates its directories to `/usr/lib/tmpfiles.d/`, each as a file asset.
Debs and RPMs run `systemd-sysusers` and `systemd-tmpfiles --create` at the
start of `postinst` and `%post`, and depend on those tools.

## Lint

```toml
[[package.lint.overrides]]
tool = "rpmlint"                # lintian, rpmlint, or namcap
tag = "statically-linked-binary"
reason = "linked statically so one binary runs on every distribution"
```

`yesb lint` checks the built debs with lintian, the RPMs with rpmlint, and
the AUR recipes with namcap, in `[deb].helper_image`, `[rpm].helper_image`,
and `[aur].srcinfo_helper_image`. Any error or warning fails, unless an
override names its tool and tag with a reason. An override that matches
nothing also fails.

## Debian and RPM

```toml
[deb]
package_name = "myapp"          # defaults to project.id
section = "utils"               # default
priority = "optional"           # default
depends = ["libexample1 (>= 1.2)"]
recommends = ["less"]           # also suggests, conflicts, breaks, provides, replaces

[deb.scripts]                   # preinst, postinst, prerm, postrm
postinst = "packaging/postinst"

[rpm]
package_name = "myapp"          # defaults to project.id
release = "1"                   # default
requires = ["example-libs >= 1.2"]
recommends = ["less"]           # also suggests, conflicts, provides, obsoletes

[rpm.scripts]                   # pre, post, preun, postun
post = "packaging/post"
```

Relationships use each format's syntax: `name (>= 1.2) | other` for deb,
`name >= 1.2` for RPM. Script paths are relative to the project root. A
`postinst` or `post` script that receives the systemd lines must start with
`#!/bin/sh`. An
RPM script runs with the interpreter named by its shebang, which must not
take arguments, or `/bin/sh` without one.

The supported build platforms are `linux/amd64` and `linux/arm64`. Package
architectures follow `[build].platforms`. RPM artifacts are named
`package-version-release.x86_64.rpm` or `package-version-release.aarch64.rpm`.

## Hosting and AUR

```toml
[hosting]
public_base_url = "https://packages.example.com"
release_prefix = "releases"     # default

[hosting.apt]                   # publish an APT repository; requires [deb]
prefix = "apt"                  # default
suite = "stable"                # default
component = "main"              # default
origin = "myapp"                # defaults to project.id
label = "My App"                # defaults to project.name or project.id

[hosting.rpm]                   # publish an RPM repository; requires [rpm]
prefix = "rpm"                  # default

[hosting.aur]
host = "aur.archlinux.org"       # default
ssh_user = "aur"                # default
maintainer = "Your Name <you@example.com>"

[aur]
package_name = "myapp"           # canonical name; defaults to project.id
source_pkgbuild = "packaging/PKGBUILD.source" # optional tagged stable source recipe
git_pkgbuild = "packaging/PKGBUILD"
git_package = "myapp-git"        # defaults to <project.id>-git
binary_package = "myapp-bin"     # defaults to <project.id>-bin
binary = true                    # publish binary_package; default false
depends = ["example-lib"]
```

`yesb publish aur` publishes every configured package: the stable source
recipe when `source_pkgbuild` is set, the development recipe when
`git_pkgbuild` is set, and the generated binary recipe when `binary = true`.
Unchanged recipes are not pushed. The binary package downloads `tar.amd64` and
`tar.arm64` from `[downloads].from`; AUR publishing uploads nothing.
Use `myapp` for tagged stable source builds, `myapp-bin` for the prebuilt
release, and `myapp-git` for development source. `source_pkgbuild` is optional;
its project-owned recipe must pin the release tag, use the canonical package
name and omit `pkgver()`. Yesb updates its static version before publishing.
Without `binary = true`, AUR publishing needs no release archives.

The `-bin` and `-git` variants default to providing the canonical package at the published
version and conflicting with its unversioned name. A generated `myapp-bin`
recipe uses `provides=("myapp=${pkgver}")` and `conflicts=('myapp')`.
Project-owned `-git` recipes must declare these themselves; evaluated `.SRCINFO`
is checked before Yesb commits or pushes. A package named exactly like the
canonical package has no default self-provision or self-conflict.

Optional `provides` and `conflicts` string arrays replace these defaults for
both variants. `provides = ["myapp={version}"]` expands `{version}` to the
published version; `conflicts = ["myapp", "old-app"]` can add another
alternative. An empty array intentionally disables that requirement. Other
shell expressions are not accepted in these manifest values.

## Homebrew

Homebrew publishing is optional and updates a project-owned tap:

```toml
[homebrew]
tap = "yourorg/tap"
remote = "git@github.com:yourorg/homebrew-tap.git"  # optional GitHub default
branch = "main"                                      # default
formula = "myapp"
binary = "myapp"                                     # defaults to package.binary

[[homebrew.assets]]
source = "share/man/man1/myapp.1"                     # path inside the archive
destination = "man1"                                  # Homebrew install method

[homebrew.archives]                                  # artifact IDs
x86_64 = "macos.amd64"
arm64 = "macos.arm64"
```

Provide both Intel and Apple Silicon archives, or one `universal` archive.
Their URLs come from `[downloads].from`, which must publish them. `yesb publish homebrew`
calculates checksums locally, writes `Formula/myapp.rb`, and pushes the tap; it
does not upload files or require R2 credentials. Optional `[[homebrew.assets]]`
entries install additional archive contents with standard Homebrew methods,
such as `man1`, `share`, and `include`; `binary` remains the shorthand for the
required executable installed into `bin`.

## Publisher helper images

```toml
[deb]
helper_image = "docker.io/yourorg/yesb-apt-helper@sha256:<64 lowercase hex digits>"

[rpm]
helper_image = "docker.io/yourorg/yesb-rpm-helper@sha256:<64 lowercase hex digits>"

[aur]
srcinfo_helper_image = "docker.io/yourorg/yesb-aur-helper@sha256:<64 lowercase hex digits>"
```

`apt` and `rpm` are publish targets only when their `helper_image` is set. Images must be pinned
by digest; mutable tags are rejected. Build, direct, Homebrew and Docker-image
operations do not require these settings. Updating an existing manifest requires
adding the corresponding helper reference; there is no host-packaging-tool
fallback. Helpers run natively and consume finished packages, with host GPG used
for signing. Credentials belong in the host environment or --env file, never in
these image references or image build arguments. Project builds remain unchanged.
