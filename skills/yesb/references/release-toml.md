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
```

`description`, `maintainer`, and `license` are required when `[deb]` or
`[rpm]` is present. AUR metadata uses `homepage`,
falling back to `repository`.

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
for `yesb build --include-appimage`.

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
`yesb publish docker --dry-run` to print the command without publishing.

The runtime Dockerfile and its contents remain project-specific. This section
does not change the packaging Dockerfile used by `yesb build`.

## Release artifacts

Release artifacts are opaque files that can be served directly, regardless of
their operating system or file type:

```toml
[[release.artifacts]]
source = "artifacts/myapp-windows.zip"       # optional external input
name = "myapp-{version}-windows.zip"
platform = "windows"                         # optional metadata
architecture = "x86_64"                      # optional metadata

[[release.artifacts]]
name = "myapp_{version}_amd64.tar.gz"        # emitted by the build

[[release.artifacts]]
name = "myapp-{version}-amd64.AppImage"      # emitted by --include-appimage
```

`name` is the final filename and may contain the `{version}` placeholder.
When `source` is set, `yesb build` copies that project-relative file into the
build output. When it is omitted, the project can emit the named file through a
separate build step before running `yesb publish direct`. `yesb build` leaves
such source-less artifacts independent of its Docker output. `platform` and
`architecture` are optional descriptive metadata. `yesb publish direct` uploads
every configured artifact to the `[hosting].release_prefix` prefix and also
publishes a matching `.sha256` file.

## Package contents

```toml
[package]
binary = "myapp"                # defaults to project.id

[[package.deb.assets]]
source = "packaging/myapp.desktop"
dest = "/usr/share/applications/myapp.desktop"
mode = 0o644

[[package.rpm.assets]]
source = "packaging/myapp.desktop"
dest = "/usr/share/applications/myapp.desktop"
mode = 0o644

[[package.archive.assets]]
source = "LICENSE"
dest = "/usr/share/licenses/myapp/LICENSE"
mode = 0o644

[package.appimage]
icon = "packaging/myapp.png"
desktop = "packaging/myapp.desktop"
```

Each asset entry requires `source` and `dest`; `mode` defaults to `0o644`.

## Debian and RPM

```toml
[deb]
package_name = "myapp"          # defaults to project.id
section = "utils"               # default
priority = "optional"           # default
depends = ["libexample1"]

[rpm]
package_name = "myapp"          # defaults to project.id
release = "1"                   # default
requires = ["example-libs"]
```

The supported build platforms are `linux/amd64` and `linux/arm64`. Package
architectures follow `[build].platforms`. RPM artifacts are named
`package-version-release.x86_64.rpm` or `package-version-release.aarch64.rpm`.

## Hosting and AUR

```toml
[hosting]
public_base_url = "https://packages.example.com"
release_prefix = "releases"     # default
apt_prefix = "apt"              # default
rpm_prefix = "rpm"              # default

[hosting.apt]
suite = "stable"                # default
component = "main"              # default
origin = "myapp"                # defaults to project.id
label = "My App"                # defaults to project.name or project.id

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
Unchanged recipes are not pushed. The binary package requires
`public_base_url` and both amd64 and arm64 release archives.
Use `myapp` for tagged stable source builds, `myapp-bin` for the prebuilt
release, and `myapp-git` for development source. `source_pkgbuild` is optional;
its project-owned recipe must pin the release tag, use the canonical package
name and omit `pkgver()`. Yesb updates its static version before publishing.
Without `binary = true`, AUR publishing needs no release archives or R2
credentials.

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

[[homebrew.archives]]
artifact = "myapp-{version}-macos-x86_64.zip"
architecture = "x86_64"
url = "https://packages.example.com/releases/myapp-{version}-macos-x86_64.zip"

[[homebrew.archives]]
artifact = "myapp-{version}-macos-arm64.zip"
architecture = "arm64"
url = "https://packages.example.com/releases/myapp-{version}-macos-arm64.zip"
```

Archives must name entries from `[[release.artifacts]]`. Provide both Intel and
Apple Silicon archives, or one `universal` archive. `yesb publish homebrew`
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
