# `release.toml` reference

The first line pins yesb. Any other version refuses to run.

```toml
yesb = "0.1.0"
```

Rules:

- Unknown sections and keys are errors.
- Paths are relative to the directory of `release.toml` and stay inside it.
- Package destinations are absolute paths without `..`.

## Project

```toml
[project]
id = "<app_name>"                # required
version_file = "VERSION"         # required
name = "<display_name>"
description = "A short package description"
maintainer = "Your Name <you@example.com>"
homepage = "https://example.com/<app_name>"
repository = "https://github.com/<owner>/<repo>"
license = "MIT"
license_file = "LICENSE"         # text for the deb copyright file
long_description = """
Paragraphs that describe the package.

Blank lines separate paragraphs."""
```

- The version file holds a version that starts with a digit, such as
  `2.3.4`, `2025.12.12.1`, or `2.3.4-rc1`. No leading `v`: `[github].tag` adds it.
- A `-` starts a pre-release, which sorts before the release:

  | Format | `2.3.4-rc1` becomes |
  |---|---|
  | deb, rpm Version | `2.3.4~rc1` |
  | RPM file name | `<app_name>-2.3.4.rc1-1.x86_64.rpm` |
  | AUR `pkgver` | `2.3.4rc1` |
  | apk `pkgver` | `2.3.4_rc1-r0` |
  | other file names, tags | `2.3.4-rc1` |

- `[deb]`, `[rpm]`, and `[apk]` require `description`, `maintainer`, and `license`.
- Package and AUR metadata use `homepage`, else `repository`.
- Without `long_description`, debs have only the synopsis and RPMs repeat it.
- Debs ship `/usr/share/doc/<package>/copyright` and `changelog.gz`. RPMs
  have `%changelog`. Each changelog has one entry for the release.
- Man and info pages are compressed with `gzip -9n`.

Builds are reproducible. One commit builds identical debs, RPMs, and archives.
Every file has the release time: `SOURCE_DATE_EPOCH`, else the last commit
time. Directories have mode `0755`.

## Build

```toml
[build]
dockerfile = "Dockerfile"       # default
context = "."                   # default
output_dir = "dist"             # default
platforms = ["linux/amd64"]     # default; also linux/arm64

[build.args]
EXAMPLE = "value"
```

yesb passes `VERSION` and `GIT_SHA` unless `[build.args]` sets them.

## Artifacts

| ID | File | Built when |
|---|---|---|
| `deb.<arch>` | `<deb.package_name>_<version>_<arch>.deb` | `[deb]` exists |
| `rpm.<arch>` | `<rpm.package_name>-<version>-<release>.<x86_64 or aarch64>.rpm` | `[rpm]` exists |
| `apk.<arch>` | `<apk.package_name>-<apk pkgver>.<x86_64 or aarch64>.apk` | `[apk]` exists |
| `tar.<arch>` | `<project.id>_<version>_linux_<arch>.tar.gz` | a destination or recipe uses it |
| `appimage.<arch>` | `<project.id>-<version>-<x86_64 or aarch64>.AppImage` | a destination uses it |

`<arch>` is `amd64` or `arm64`, one per `[build].platforms` entry.

```toml
[artifacts.windows]
file = "<app_name>-{version}-windows.zip"  # required; may contain {version}
source = "artifacts/<app_name>-windows.zip" # optional; yesb build copies it to dist/
```

- IDs use lowercase letters, digits, `.`, `_`, and `-`.
- IDs that start with `deb`, `rpm`, `apk`, `tar`, or `appimage` are reserved.
- Without `source`, put `file` in the output directory after `yesb build`,
  which replaces that directory. A CI job can download it there before
  `yesb publish`.

## Direct and GitHub

```toml
[direct]
artifacts = ["tar.amd64", "tar.arm64", "windows"]

[github]
repository = "<owner>/<repo>"   # default: [project].repository on github.com
tag = "v{version}"              # default; {version} is the only placeholder
artifacts = ["deb.amd64", "tar.amd64"]

[downloads]
from = "direct"                 # or "github"; needed only when both exist
```

- `direct` uploads each ID and a `.sha256` file under `[hosting].release_prefix`,
  then sets `<release_prefix>/<project.id>.latest` to the version.
- `github` creates the release with GitHub-generated notes and uploads each ID
  and `SHA256SUMS`. A missing tag is created at the local `HEAD`, which must be
  pushed.
- `[downloads].from` is where AUR and Homebrew recipes and the install script
  download from. It must publish every ID they use. `direct` needs
  `[hosting].public_base_url`. Without `[downloads]`, it is the only one of
  `[direct]` and `[github]` that exists.

## Install script

```toml
[install]
```

`yesb build` writes `dist/install`, a POSIX `sh` installer. It tries, in order:

| Method | Needs | Installs |
|---|---|---|
| `apt` | `[hosting.apt]`, `apt-get`, root, `sudo`, or `doas` | from the APT repo |
| `rpm` | `[hosting.rpm]`, `dnf`, `yum`, or `zypper`, root, `sudo`, or `doas` | from the RPM repo |
| `apk` | `[hosting.apk]`, `apk`, root, `sudo`, or `doas` | from the Alpine repo |
| `tar` | `tar.<arch>` in `[downloads].from` | `usr/` from the tarball to `/usr/local`, or `~/.local` |

```sh
install --version 1.2.3 --method tar --prefix ~/apps
MYAPP_VERSION=1.2.3 install            # project.id in uppercase, then _VERSION; --version wins
```

The script prints each command it runs as root. On openSUSE, `[rpm].requires`
must use names openSUSE also has.

The apt, rpm, and apk methods add the repository once, named after
`[hosting] origin`. Projects sharing a repository share these files:

```text
/etc/apt/keyrings/<origin>-archive-keyring.asc
/etc/apt/sources.list.d/<origin>.sources
/etc/yum.repos.d/<origin>.repo          # /etc/zypp/repos.d/ on openSUSE
/etc/apk/keys/<origin>.rsa.pub          # plus a line in /etc/apk/repositories
```

When a source already points at the repository URL, under any name, the
script installs from it and adds nothing.

The tarball method reads the latest version from `<project.id>.latest`, or
from GitHub's latest release, and checks the SHA-256. On macOS the script
prints `brew install` when `[homebrew]` is set.

## Package contents

The Dockerfile's last stage holds the files to install, at their installed
paths. yesb packages it as the deb, RPM, and tar of each platform.

```dockerfile
FROM scratch
COPY --from=build /src/target/release/<app_name> /usr/bin/<app_name>
COPY --chmod=0755 packaging/<app_name>-helper /usr/bin/
COPY packaging/<app_name>.desktop /usr/share/applications/
COPY share/ /usr/share/<app_name>/
```

- Files keep their modes. Everything is owned by `root:root`.
- RPMs own the directories named after the package, such as
  `/usr/share/<app_name>`, and empty directories.

| Path | deb | RPM |
|---|---|---|
| `/etc/...` | conffile | `%config(noreplace)` |
| `/usr/share/licenses/...` | left out, `copyright` has the license | `%license` |
| `/usr/share/doc/...` | file | `%doc` |

To run a service as its own user, ship files to `/usr/lib/sysusers.d/` and
`/usr/lib/tmpfiles.d/`. The deb `postinst` and RPM `%post` then start with
`systemd-sysusers` and `systemd-tmpfiles --create`, and the packages depend
on those tools.

### AppImage

An AppImage bundles the libraries its binary links, so it builds in your build
environment. yesb builds the stage named `appimage` when a destination uses an
`appimage.*` ID:

```dockerfile
FROM scratch AS files
COPY --from=build /app/<app_name> /usr/bin/<app_name>
COPY packaging/<app_name>.desktop /usr/share/applications/
COPY packaging/<app_name>.png /usr/share/icons/hicolor/256x256/apps/

# needs python3, ldd, glib-compile-schemas, mksquashfs,
# and /usr/local/share/appimage-runtime
FROM build AS appimage-build
COPY --from=files / /build/
COPY --from=yesb / /yesb/
RUN python3 /yesb/appimage.py

FROM scratch AS appimage
COPY --from=appimage-build /output/ /

FROM files
```

```toml
[appimage]
binary = "/usr/bin/<app_name>"  # default: /usr/bin/<project.id>
icon = "/usr/share/icons/hicolor/256x256/apps/<app_name>.png"
desktop = "/usr/share/applications/<app_name>.desktop"
```

## Lint

```toml
[[lint.overrides]]
tool = "rpmlint"                # lintian, rpmlint, or namcap
tag = "statically-linked-binary"
reason = "linked statically so one binary runs on every distribution"
```

`yesb lint` fails on any error or warning without an override. An override
that matches nothing also fails.

## Debian and RPM

```toml
[deb]
helper_image = "docker.io/<owner>/yesb-apt-helper@sha256:<digest>"  # default: yesb's image
package_name = "<app_name>"     # default: project.id
section = "utils"               # default
priority = "optional"           # default
depends = ["libexample1 (>= 1.2) | other"]
recommends = ["less"]           # also suggests, conflicts, breaks, provides, replaces

[deb.scripts]                   # preinst, postinst, prerm, postrm
postinst = "packaging/postinst"

[rpm]
helper_image = "docker.io/<owner>/yesb-rpm-helper@sha256:<digest>"  # default: yesb's image
package_name = "<app_name>"     # default: project.id
release = "1"                   # default
requires = ["example-libs >= 1.2"]
recommends = ["less"]           # also suggests, conflicts, provides, obsoletes

[rpm.scripts]                   # pre, post, preun, postun
post = "packaging/post"
```

- RPMs require the libraries their binaries link, found by `rpmbuild`. List
  only other needs in `requires`, such as programs the app runs. Debs get no
  automatic library dependencies: list them in `depends`.
- Script paths are relative to the project root.
- A `postinst` or `post` script that gets the systemd lines must start with
  `#!/bin/sh`.
- An RPM script runs with its shebang interpreter, which takes no arguments.
  Without a shebang, it runs with `/bin/sh`.

Each yesb version names its own helper images. Set `helper_image` only to
use your own build, pinned by digest. See the README.

## Alpine

```toml
[apk]
package_name = "<app_name>"     # default: project.id
release = "0"                   # default; the -r0 in 1.2.3-r0
stage = "alpine"                # default: the Dockerfile's last stage
depends = ["ca-certificates"]   # Alpine package names
```

Alpine has musl, not glibc. `yesb build` refuses an apk whose binaries need
glibc. Static binaries work from the last stage. Otherwise build against musl
and copy the installed files into their own stage:

```dockerfile
FROM alpine:3.22 AS musl-build
RUN apk add build-base && make

FROM scratch AS alpine
COPY --from=musl-build /src/<app_name> /usr/bin/<app_name>
```

`yesb build` signs apks with the unencrypted RSA key in
`APK_PRIVATE_KEY_FILE`, and `yesb publish apk` requires it:

```sh
openssl genrsa -out apk.rsa 4096
```

Pre-release suffixes must be `-alpha`, `-beta`, `-pre`, or `-rc`, optionally
followed by digits. apk rejects others.

## Hosting

```toml
[hosting]
public_base_url = "https://packages.example.com"
release_prefix = "releases"     # default
origin = "<origin>"             # repository name; default: project.id
label = "<display_name>"        # default: project.name, else project.id

[hosting.apt]                   # turns on the apt target; requires [deb]
prefix = "apt"                  # default
suite = "stable"                # default
component = "main"              # default
history = "direct"              # optional: "direct" or "github"

[hosting.rpm]                   # turns on the rpm target; requires [rpm]
prefix = "rpm"                  # default
history = "github"              # optional

[hosting.apk]                   # turns on the apk target; requires [apk]
prefix = "alpine"               # default
history = "direct"              # optional; "github" is not supported
```

Several projects can publish into one repository. They must set the same
`origin` and `label`, or `yesb plan` blocks.

Each repository holds the signing key as `pubkey.asc` and `pubkey.gpg`, with
the same armored contents. The RPM repository also holds `<origin>.repo`:

```sh
sudo dnf config-manager addrepo --from-repofile=https://packages.example.com/rpm/<origin>.repo
```

The Alpine repository holds its key as `<origin>.rsa.pub`:

```sh
wget -O /etc/apk/keys/<origin>.rsa.pub https://packages.example.com/alpine/<origin>.rsa.pub
echo https://packages.example.com/alpine >> /etc/apk/repositories
apk add <app_name>               # or <app_name>=1.2.3-r0
```

| `history` | Lists | Old packages come from |
|---|---|---|
| unset | current version | nowhere |
| `"direct"` | every version since `history` was set | storage |
| `"github"` | every version since `history` was set | GitHub releases |

`"github"` needs:

- `[github].artifacts` with every `deb.<arch>` or `rpm.<arch>`
- `[hosting].public_base_url`
- a redirect from `<apt prefix>/pool/gh/` or `<rpm prefix>/gh/` to
  `https://github.com/<repository>/releases/download/`

```nginx
location /apt/pool/gh/ {
    rewrite ^/apt/pool/gh/(.*)$ https://github.com/<owner>/<repo>/releases/download/$1 redirect;
}
```

`yesb plan` blocks until the redirect works.

## Docker

```toml
[docker]
image = "docker.io/<owner>/<app_name>"  # no tag or digest
dockerfile = "Dockerfile.runtime"       # default
context = "."                           # default
platforms = ["linux/amd64", "linux/arm64"]  # default: [build].platforms
target = "runtime"                      # optional stage name
publish_latest = false                  # default; true also pushes :latest

[docker.args]
EXAMPLE = "value"
```

`yesb publish docker` pushes `<image>:<version>`. Log in with `docker login`
first.

## AUR

```toml
[aur]
srcinfo_helper_image = "docker.io/<owner>/yesb-aur-helper@sha256:<digest>"  # default: yesb's image
maintainer = "Your Name <you@example.com>"  # default: project.maintainer

[aur.source]                    # package <app_name>, built from the release tag
recipe = "packaging/PKGBUILD"
name = "<app_name>"             # default: project.id

[aur.git]                       # package <app_name>-git, built from the latest commit
recipe = "packaging/PKGBUILD.git"
name = "<app_name>-git"         # default: <source name>-git

[aur.bin]                       # package <app_name>-bin, generated from tar.amd64 and tar.arm64
name = "<app_name>-bin"         # default: <source name>-bin
depends = ["example-lib"]
provides = ["<app_name>={version}"]  # replaces the default
conflicts = ["<app_name>", "old-app"] # replaces the default
```

Each table turns on its package. `yesb publish aur` pushes only changed
recipes to `aur@aur.archlinux.org`.

The `[aur.source]` recipe must:

- pin the tag, as in `#tag=v${pkgver}`
- have no `pkgver()` function
- use the package's `name`

yesb sets its `pkgver` for each release. For pre-releases, set `_version=` in
the recipe and pin `#tag=v${_version}`. yesb sets `_version` to the version
with its `-`.

`<app_name>-git` and `<app_name>-bin` must provide and conflict with `<app_name>`. A
generated recipe has:

```sh
provides=("<app_name>=${pkgver}")
conflicts=('<app_name>')
```

Write the same lines in your `-git` recipe, with double quotes so `${pkgver}`
expands. yesb checks the `.SRCINFO` before it pushes. `provides` and
`conflicts` in `[aur.git]` or `[aur.bin]` replace these defaults for that
package. `{version}` is their only placeholder. An empty array turns the
check off.

## Homebrew

```toml
[homebrew]
tap = "<owner>/tap"
remote = "git@github.com:<owner>/homebrew-tap.git"  # default for a GitHub tap
branch = "main"                 # default
formula = "<app_name>"
binary = "<app_name>"           # default: project.id; installed into bin

[[homebrew.assets]]                # macOS only
source = "share/man/man1/<app_name>.1"  # path in the archive
destination = "man1"                # Homebrew install method, such as man1, share, include

[homebrew.archives]             # artifact IDs; list macOS, Linux, or both
macos_amd64 = "macos.amd64"
macos_arm64 = "macos.arm64"     # or: macos = "macos", one universal archive
linux_amd64 = "tar.amd64"
linux_arm64 = "tar.arm64"
```

Homebrew runs on macOS and Linux. The formula gives each OS its own
archives. With one OS listed, it also has `depends_on :macos` or
`depends_on :linux`.

On Linux, Homebrew installs the whole `tar.<arch>` tree into its prefix, so
man pages and completions need no `assets`. On macOS, it installs `binary`
and each asset.

`yesb publish homebrew` computes checksums locally, writes
`Formula/<app_name>.rb`, and pushes the tap. It uploads nothing.
