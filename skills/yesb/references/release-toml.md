# `release.toml` reference

The first line pins yesb. Any other version refuses to run.

```toml
yesb = "0.3.3"
```

A `release.toml` reads in three blocks: what yesb builds, where files are
published, and where users install from.

Rules:

- Unknown sections and keys are errors.
- Every name a value uses is a section in the same file, such as `"deb"` for
  `[packages.<name>.deb]` or `"bucket"` for `[bucket]`. An unknown name is an
  error that lists the names the file defines.
- Paths are relative to the directory of `release.toml` and stay inside it.
- Package destinations are absolute paths without `..`.

`yesb config` prints the file with every default written in, marked
`# default`.

## Project

```toml
[project]
id = "<app_name>"                # required
version_file = "VERSION"         # required
name = "<display_name>"
maintainer = "Your Name <you@example.com>"
homepage = "https://example.com/<app_name>"
repository = "https://github.com/<owner>/<repo>"
license = "MIT"
license_file = "LICENSE"         # text for the deb copyright file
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

- debs, RPMs, and apks require `maintainer` and `license`.
- Package and AUR metadata use `homepage`, else `repository`.
- Debs ship `/usr/share/doc/<package>/copyright` and `changelog.gz`. RPMs
  have `%changelog`. Each changelog has one entry for the release.
- Man and info pages are compressed with `gzip -9n`.

Builds are reproducible. One commit builds identical debs, RPMs, apks, and archives.
Every file has the release time: `SOURCE_DATE_EPOCH`, else the last commit
time. Directories have mode `0755`.

## Build

```toml
[build]
dockerfile = "Dockerfile"       # default
context = "."                   # default
output_dir = "dist"             # default
platforms = ["linux/amd64", "linux/arm64"]  # required to build a package or archive

[build.args]
EXAMPLE = "value"
```

yesb passes `VERSION` and `GIT_SHA` unless `[build.args]` sets them.

## Packages

```toml
[packages.<app_name>]
description = "A short package description"  # required for deb, rpm, and apk
stage = "<app_name>"            # required: the Dockerfile stage with the files to install
long_description = """
Paragraphs that describe the package.

Blank lines separate paragraphs."""
```

Each `[packages.<name>]` is one package, named `<name>` in every format.
Names use lowercase letters, digits, `+`, and `-`. The project, build,
stores, and repositories are shared, so a tool and its server declare one
table each:

```toml
[packages.<app_name>]
description = "The command"
stage = "cli"

[packages.<app_name>-server]
description = "The server"
stage = "server"
```

Without `long_description`, debs have only the synopsis and RPMs repeat it.

## Package contents

The package's `stage` holds the files to install, at their installed paths.
yesb packages it as the deb, RPM, apk, and archive of each platform.

```dockerfile
FROM scratch AS <app_name>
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

An AppImage bundles the libraries its ELF files link, so it builds in your build
environment. yesb builds the AppImage's `stage`:

```dockerfile
FROM scratch AS <app_name>
COPY --from=build /app/<app_name> /usr/bin/<app_name>
COPY packaging/<app_name>.desktop /usr/share/applications/
COPY packaging/<app_name>.png /usr/share/icons/hicolor/256x256/apps/

# needs python3, ldd, glib-compile-schemas, mksquashfs,
# and /usr/local/share/appimage-runtime. /build must hold only the
# package tree: build sources in another directory, not WORKDIR /build.
# /output must be empty: yesb takes every file in it as build output.
FROM build AS appimage-build
COPY --from=<app_name> / /build/
COPY --from=yesb / /yesb/
RUN python3 /yesb/appimage.py

FROM scratch AS appimage
COPY --from=appimage-build /output/ /
```

```toml
[packages.<app_name>.appimage]  # builds <app_name>.appimage.<arch>
stage = "appimage"              # required
binary = "/usr/bin/<app_name>"  # default: /usr/bin/<package name>
icon = "/usr/share/icons/hicolor/256x256/apps/<app_name>.png"
desktop = "/usr/share/applications/<app_name>.desktop"
```

Docker's arm64 emulation cannot start an aarch64 AppImage: it fails with
`Exec format error`. Test it on an arm64 machine.

## Debian and RPM

```toml
[packages.<app_name>.deb]
section = "utils"               # default
priority = "optional"           # default
depends = ["libexample1 (>= 1.2) | other"]
recommends = ["less"]           # also suggests, conflicts, breaks, provides, replaces

[packages.<app_name>.deb.scripts]  # preinst, postinst, prerm, postrm
postinst = "packaging/postinst"

[packages.<app_name>.rpm]
release = "1"                   # default
requires = ["example-libs >= 1.2"]
recommends = ["less"]           # also suggests, conflicts, provides, obsoletes

[packages.<app_name>.rpm.scripts]  # pre, post, preun, postun
post = "packaging/post"
```

- `{version}` in a relation is this release's version. Use it to require a
  package of the same release, as in `"<app_name> (= {version})"`. Without
  it, any version satisfies the relation.

- RPMs require the libraries their binaries link, found by `rpmbuild`. List
  only other needs in `requires`, such as programs the app runs. Debs get no
  automatic library dependencies: list them in `depends`.
- Script paths are relative to the project root.
- A `postinst` or `post` script that gets the systemd lines must start with
  `#!/bin/sh`.
- An RPM script runs with its shebang interpreter, which takes no arguments.
  Without a shebang, it runs with `/bin/sh`.

## Alpine

```toml
[packages.<app_name>.apk]
release = "0"                   # default; the -r0 in 1.2.3-r0
stage = "alpine"                # default: the package's stage
depends = ["ca-certificates"]   # Alpine package names; {version} is <version>-r<release>
```

Alpine has musl, not glibc. `yesb build` refuses an apk whose binaries need
glibc. Static binaries work from the package's stage. Otherwise build against
musl and copy the installed files into their own stage:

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

## Archive and other files

```toml
[packages.<app_name>.archive]   # builds <app_name>.archive.<arch>; usually empty

[artifacts.windows]
file = "<app_name>-{version}-windows.zip"  # required; may contain {version}
source = "artifacts/<app_name>-windows.zip" # optional; yesb build copies it to dist/
```

Each section builds files, and its name is how other sections refer to them.
`<p>` is the package name:

| Name | File | Built by |
|---|---|---|
| `<p>.deb` | `<p>_<version>_<arch>.deb` | `[packages.<p>.deb]` |
| `<p>.rpm` | `<p>-<version>-<release>.<x86_64 or aarch64>.rpm` | `[packages.<p>.rpm]` |
| `<p>.apk` | `<p>-<apk pkgver>.<x86_64 or aarch64>.apk` | `[packages.<p>.apk]` |
| `<p>.archive` | `<p>_<version>_linux_<arch>.tar.gz` | `[packages.<p>.archive]` |
| `<p>.appimage` | `<p>-<version>-<x86_64 or aarch64>.AppImage` | `[packages.<p>.appimage]` |
| `<p>.install_script` | `<p>-install.sh` | `[packages.<p>.install_script]` |
| `<name>` | `file` | `[artifacts.<name>]` |

- `<p>.deb` means one file per `[build].platforms` entry. `<p>.deb.amd64`
  names one of them.
- A format name alone, such as `deb` or `install_script`, means that format of
  every package. Inside `[packages.<p>]`, it means `<p>`'s files.
- `<arch>` is `amd64` or `arm64`.
- Names use lowercase letters, digits, `.`, `_`, and `-`. Names that start
  with a format name, a package name, or `tar` are reserved.
- Without `source`, put `file` in the output directory after `yesb build`,
  which replaces that directory. A CI job can download it there before
  `yesb publish`.

`yesb build` builds every declared format of every package. `yesb build`
fails with nothing to build.

## Bucket and GitHub

```toml
[bucket]
url = "https://packages.example.com"
origin = "<origin>"             # repository name; required with a repository
label = "<display_name>"        # default: project.name, else project.id
prefix = "releases"             # default
artifacts = ["archive", "install_script", "windows"]

[github]
repository = "<owner>/<repo>"   # default: [project].repository on github.com
tag = "v{version}"              # required; {version} is the only placeholder
artifacts = ["deb", "rpm", "archive", "install_script", "windows"]
```

- `[bucket]` is S3-compatible storage served at `url`. With `artifacts`, the
  `bucket` target uploads each file and a `.sha256` below `prefix`, then sets
  `<prefix>/<project.id>.latest` to the version. Published files never
  change, except the install script, which serves every version.
- Repositories live in the bucket too, so they need `[bucket]` even without
  `artifacts`.
- `github` creates the release with GitHub-generated notes and uploads each
  file and `SHA256SUMS`. A missing tag is created at the local `HEAD`, which
  must be pushed.

## Repositories

```toml
[repositories.apt]              # the apt target
from = "bucket"                 # required; the only option
prefix = "apt"                  # default
suite = "stable"                # default
component = "main"              # default
history = "github"              # optional: "bucket" or "github"

[repositories.rpm]              # the rpm target
from = "bucket"
prefix = "rpm"                  # default
history = "github"              # optional

[repositories.apk]              # the apk target
from = "bucket"
prefix = "alpine"               # default
history = "bucket"              # optional; "github" is not supported
```

A repository serves every package with its format, and one publish adds them
all. Several projects can publish into one repository. They must set the same
`[bucket]` `origin` and `label`, or `yesb plan` blocks.

`yesb publish rpm` keeps the current and previous `repodata/` index sets and
deletes older ones, so clients with a cached index still resolve.

Each repository holds the signing key as `pubkey.asc` and `pubkey.gpg`, with
the same armored contents. The RPM repository also holds `<origin>.repo`:

```sh
sudo dnf config-manager addrepo --from-repofile=https://packages.example.com/rpm/<origin>.repo
```

The Alpine repository holds its key as `<origin>.rsa.pub`:

```sh
wget -O /etc/apk/keys/<origin>.rsa.pub https://packages.example.com/alpine/<origin>.rsa.pub
echo https://packages.example.com/alpine >> /etc/apk/repositories
apk add <app_name>              # or <app_name>=1.2.3-r0
```

Set `history` per project. In a shared RPM repository, upgrade every publisher
to 0.3.3 or later before publishing. Earlier versions can drop other projects'
GitHub entries. Compare paths and SHA-256 digests with the last complete index.
Upgrading alone cannot restore entries already missing.

| `history` | Lists | Old packages come from |
|---|---|---|
| unset | latest version | nowhere |
| `"bucket"` | every version since `history` was set | the bucket |
| `"github"` | every version since `history` was set | GitHub releases |

`"github"` needs:

- `deb` or `rpm` in `[github] artifacts`
- `GH_TOKEN` or `GITHUB_TOKEN` in each APT and RPM publishing step
- a redirect from `<apt prefix>/pool/gh/<repo>/<tag>/<file>` or
  `<rpm prefix>/gh/<repo>/<tag>/<file>` to
  `https://github.com/<owner>/<repo>/releases/download/<tag>/<file>`

Use the repository slug from `[github] repository`. For example, `org/tools`
uses `tools` even if the package is called `cli`. Keep existing rules for
previously indexed `gh/<tag>/<file>` paths. Through yesb 0.3.1, new entries
also use that shorter format. Check the project’s pinned version first.

`yesb plan` checks the exact Location header of a HEAD request before publishing.

## Install script

```toml
[packages.<app_name>.install_script]
from = "bucket"                 # optional: where the archive fallback downloads
```

`yesb build` writes `dist/<app_name>-install.sh`, a POSIX `sh` installer of
that package. List `install_script` in `[bucket]` or `[github]` `artifacts` to
publish it. In the bucket it stays at `<prefix>/<app_name>-install.sh`. On
GitHub, `releases/latest/download/<app_name>-install.sh` serves the newest.

It tries, in order:

| Method | Needs | Installs |
|---|---|---|
| `apt` | the package's deb, `[repositories.apt]`, `apt-get`, root, `sudo`, or `doas` | from the APT repo |
| `rpm` | the package's RPM, `[repositories.rpm]`, `dnf`, `yum`, or `zypper`, root, `sudo`, or `doas` | from the RPM repo |
| `apk` | the package's apk, `[repositories.apk]`, `apk`, root, `sudo`, or `doas` | from the Alpine repo |
| `tar` | `from`, which publishes the package's archive | `usr/` from the archive to `/usr/local`, or `~/.local` |

```sh
install --version 1.2.3 --method tar --prefix ~/apps
MYAPP_VERSION=1.2.3 install            # package name in uppercase, then _VERSION; --version wins
```

The script prints each command it runs as root. On openSUSE, RPM `requires`
must use names openSUSE also has.

The apt, rpm, and apk methods add the repository once, named after
`[bucket] origin`. Projects sharing a repository share these files:

```text
/etc/apt/keyrings/<origin>-archive-keyring.asc
/etc/apt/sources.list.d/<origin>.sources
/etc/yum.repos.d/<origin>.repo          # /etc/zypp/repos.d/ on openSUSE
/etc/apk/keys/<origin>.rsa.pub          # plus a line in /etc/apk/repositories
```

When a source already points at the repository URL, under any name, the
script installs from it and adds nothing.

The tar method reads the latest version from `<project.id>.latest`, or from
GitHub's latest release, and checks the SHA-256. On macOS the script prints
`brew install` when the package has `[packages.<app_name>.homebrew]`.

## AUR

```toml
[packages.<app_name>.aur]
maintainer = "Your Name <you@example.com>"  # default: project.maintainer

[packages.<app_name>.aur.source]  # package <app_name>, built from the release tag
recipe = "packaging/PKGBUILD"
name = "<app_name>"             # default: the package name

[packages.<app_name>.aur.git]   # package <app_name>-git, built from the latest commit
recipe = "packaging/PKGBUILD.git"
name = "<app_name>-git"         # default: <source name>-git

[packages.<app_name>.aur.bin]   # package <app_name>-bin, generated from the package's archive
from = "bucket"                 # required: "bucket" or "github", which publishes the archive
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
conflicts=(<app_name>)
```

Write the same lines in your `-git` recipe, with double quotes so `${pkgver}`
expands. yesb checks the `.SRCINFO` before it pushes. `provides` and
`conflicts` in `[aur.git]` or `[aur.bin]` replace these defaults for that
package. `{version}` is their only placeholder. An empty array turns the
check off. AUR package names differ across all packages.

## Homebrew

```toml
[packages.<app_name>.homebrew]
tap = "<owner>/tap"
from = "bucket"                 # required: "bucket" or "github", which publishes the archives
remote = "git@github.com:<owner>/homebrew-tap.git"  # default for a GitHub tap
branch = "main"                 # default
formula = "<app_name>"          # required
binary = "<app_name>"           # path in the macOS archive; default: the package name

[[packages.<app_name>.homebrew.assets]]  # macOS only
source = "share/man/man1/<app_name>.1"  # path in the archive
destination = "man1"                # Homebrew install method, such as man1, share, include

[packages.<app_name>.homebrew.archives]  # list macOS, Linux, or both
macos_amd64 = "macos_amd64"     # [artifacts.macos_amd64]
macos_arm64 = "macos_arm64"     # or: macos = "macos", one universal archive
linux = "archive"               # this package's archive; needs amd64 and arm64
```

Homebrew runs on macOS and Linux. The formula gives each OS its own
archives. With one OS listed, it also has `depends_on :macos` or
`depends_on :linux`.

On Linux, Homebrew installs the whole archive tree into its prefix, so
man pages and completions need no `assets`. On macOS, it installs `binary`
and each asset.

`yesb publish homebrew` computes checksums locally, writes
`Formula/<app_name>.rb`, and pushes the tap. Packages that share a tap get one
commit. It uploads nothing.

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

## Lint

```toml
[[lint.overrides]]
tool = "rpmlint"                # lintian, rpmlint, or namcap
tag = "statically-linked-binary"
reason = "linked statically so one binary runs on every distribution"
```

`yesb lint` fails on any error or warning without an override. An override
that matches nothing also fails.

## Helper images

```toml
[helper_images]
apt = "docker.io/<owner>/yesb-apt-helper@sha256:<digest>"  # default: yesb's image
rpm = "docker.io/<owner>/yesb-rpm-helper@sha256:<digest>"
aur = "docker.io/<owner>/yesb-aur-helper@sha256:<digest>"
```

Each yesb version names its own helper images. Set them only to use your own
build, pinned by digest. See the README.
