# Changelog

## 0.3.3

### Fixed

- Preserve GitHub-backed RPMs from other projects in a shared repository.
  Stop before signing or uploading if another project's indexed package
  disappears, moves or changes digest. Upgrade every publisher that writes
  to the repository. Previously dropped entries require a separate restore.

## 0.3.2

### Changed

- Stop Docker publishing on registry inspection errors unless Buildx reports
  that the requested tag is missing.
- Disable checkout credential persistence in generated GitHub workflows.

- GitHub history now includes the repository name in APT and RPM paths.
  Configure redirects for `apt/pool/gh/<repo>/<tag>/<file>` and
  `rpm/gh/<repo>/<tag>/<file>` before upgrading. Keep old redirects for
  previously indexed entries.

### Added

- Standalone migration scripts for verified GitHub release backfills,
  Linux package recovery and local APT and RPM index previews.

## 0.3.1

No code changes. The helper images are 0.3.0's.

### Changed

- The README shows `yesb serve apt` for an install test, and how the
  `yesb ci init` workflow reads secrets from a GitHub environment.

## 0.3.0

### Breaking

One `release.toml` describes several packages. Each package is a
`[packages.<name>]` table that names the Dockerfile stage with its files.
To upgrade a single-package project:

- Name the Dockerfile's last stage, the one with the installed files:
  `FROM scratch AS <id>`.
- Add `[packages.<id>]` with `stage = "<id>"`. Move `description` and
  `long_description` there from `[project]`.
- Rename `[deb]`, `[rpm]`, `[apk]`, `[archive]`, `[appimage]`, `[aur.*]`,
  `[homebrew]`, and `[install_script]` to `[packages.<id>.deb]` and so on.
- Move `[deb.repository]`, `[rpm.repository]`, and `[apk.repository]` to
  `[repositories.apt]`, `[repositories.rpm]`, and `[repositories.apk]`.
- Delete `package_name`. The package name is the table name.
- Add `stage = "appimage"` to `[packages.<id>.appimage]`.
- Rename single-file names: `deb.amd64` is `<id>.deb.amd64`. `deb`,
  `archive`, and `install_script` still mean every package's files.
- A project with a second config for another package merges it as a second
  `[packages.<name>]` table, with its own Dockerfile stage. Rebase the
  second file's relative paths, such as AUR `recipe`, onto the project root.

Before:

```toml
[project]
id = "app"
description = "An app"

[deb]

[deb.repository]
from = "bucket"
```

After:

```toml
[project]
id = "app"

[packages.app]
description = "An app"
stage = "app"

[packages.app.deb]

[repositories.apt]
from = "bucket"
```

Other changes:

- `yesb build` no longer copies the `[aur.git]` recipe into `dist/`.
  `yesb publish aur` reads the recipe from its path.
- The install script installs its package. Its version variable is the
  package name, such as `APP_SERVER_VERSION`.
- The helper images change. Pinned `[helper_images]` need the new release's
  images.
- `yesb lint` trusts the `GPG_KEY_ID` key when it checks RPMs, so rpmlint
  no longer reports `unknown-key`. Delete `unknown-key` from
  `[[lint.overrides]]`.

### Added

- `{version}` in package relations pins the release, as in
  `depends = ["app (= {version})"]`.
- `yesb serve --port`. Without it, `serve` takes the first free port from 8080.
- With `GPG_KEY_ID` set, `yesb serve apt` and `yesb serve rpm` sign the
  repository, and the test commands install with signature checks on.

### Fixed

- `plan` and `publish` of an RPM repository crashed with `'frozenset' object has no attribute 'add'`.
- `yesb serve` listens on 127.0.0.1 only, and its commands use that
  address. Alpine's `wget` resolved `localhost` to `::1` and failed.
- A signing key created after the release commit failed to sign RPMs.
  Signatures now take the later of the two times.
- AppImages bundle the libraries of every ELF file in the stage, such as
  plugins, not only those of the main binary.
- `plan homebrew` blocks when a macOS archive lacks the binary or an asset
  `source`.
- The `yesb ci init` workflow did not pass `AWS_REGION`, so publishing to
  AWS S3 failed. It is optional, as `AWS_ENDPOINT_URL` is: R2 needs no
  region and AWS S3 no endpoint.
- The `yesb ci init` lint step lacked `GPG_KEY_ID`, so rpmlint reported
  signed RPMs as `unknown-key`. Rerun `yesb ci init --force` or add it.
- `yesb serve rpm` printed a heredoc that broke when pasted. It now prints
  one `printf` line. `yesb serve apt` uses `debian:stable`.
- `plan aur` showed unchanged packages as `0.3.1 -> 0.3.1`.
- `plan rpm` listed different index file names than `publish rpm` then
  uploaded, because the helper got a new copy time for each RPM.
- `[aur.bin]` required amd64 and arm64 archives even when `[build] platforms`
  had one. The recipe now lists the built architectures only.
- A missing `[artifacts.<name>]` file without a `source` said
  `run yesb build`, which does not make it. The message now says to copy it
  into the output directory after `yesb build`.
- `publish rpm` left every earlier set of `repodata/` index files in the
  bucket. It now deletes all but the current and previous sets. The first
  publish with this version deletes the ones earlier releases left.

## 0.2.0

### Breaking

- yesb is a PyPI package: `uvx yesb@<version>`. Submodule scripts are removed.
- `release.toml` starts with `yesb = "<version>"`. Unknown keys are errors.
- yesb builds the deb, RPM, and tar from the files in the Dockerfile's last stage. Replace the packaging stage with a last stage that copies the binary to `/usr/bin/<binary>` and each `[[package.assets]]` `source` to its `dest`. For `mode`, set modes in an earlier stage with `install -Dm644 <source> /out/<dest>`, then `COPY --from=<stage> /out/ /`. Avoid `COPY --chmod`: it also gives the directories it creates the file's mode, and the build fails with `permission denied`. Then delete `[package].binary` and `[[package.assets]]`. An asset limited by `formats` now ships in every format, except that debs leave out `/usr/share/licenses`. Install extra license files to `/usr/share/doc/<package>/` to keep them in the deb. Where formats put one file at different paths, keep one path.
- AppImages build from a Dockerfile stage named `appimage` that runs `python3 /yesb/appimage.py`. `[appimage]` takes installed paths, plus `binary`. `INCLUDE_APPIMAGE` is no longer passed.
- `--dry-run` is `yesb plan`. `yesb publish` needs targets or `--all`.
- `release.toml` reads in three blocks: what yesb builds, where files are published, and where users install from. Every name a value uses is a section in the same file. An unknown name is an error that lists the names the file defines.
- `[[release.artifacts]]` is `[artifacts.<name>]`. Built files are named by their section: `deb`, `rpm`, `apk`, `archive`, and `appimage`. `[artifacts.<name>]` builds nothing, so a tarball the submodule built is `[archive]`. List names in `[bucket] artifacts` or `[github] artifacts` to publish them.
- `yesb build` builds only those formats and replaces `dist/`. Give each other `[artifacts.<name>]`, such as a macOS or Windows build, a `source`, or put its file in `dist/` after `yesb build`. `source` copies a file that exists before the build, so make files repacked from the build's archive after it. yesb gzips man pages, so Homebrew asset `source` paths to them end in `.gz`.
- `[hosting]` is `[bucket]`. `public_base_url` is `url`, and `release_prefix` is `prefix`.
- `[hosting.apt]` is `[deb.repository]`, and `[hosting.rpm]` is `[rpm.repository]`. Each needs `from = "bucket"` and turns on its target. `apt_prefix` and `rpm_prefix` are `prefix` in the repository.
- `[aur.bin]` and `[homebrew]` need `from = "bucket"` or `from = "github"`, where they download archives. `[[homebrew.archives]]` is `[homebrew.archives]`, and its `url` is removed.
- Helper images moved to `[helper_images]`: `[deb] helper_image` is `apt`, `[rpm] helper_image` is `rpm`, and `[aur] srcinfo_helper_image` is `aur`. Delete them to use the images each yesb version names. yesb refuses an apt or rpm helper image whose helper code differs from its own.
- `yesb build` signs RPMs. Set `GPG_KEY_ID` for the build.
- `[deb].architectures`, `[rpm].architectures`, `[aur].architectures`, and `[hosting.signing]` are removed. `[build] platforms` sets the architectures.
- The top-level `[artifacts]` table of `deb`, `rpm`, and `archive` globs is removed. List the formats in `[bucket] artifacts`.
- The submodule built the `-bin` AUR package and published RPMs without a table. Add `[aur.bin]` and `[rpm.repository]`, each with `from = "bucket"`, to keep them.
- `[archive]` builds the archives, named `<project.id>_<version>_linux_<arch>.tar.gz`. Update links to the old names.
- AppImages are named `<project.id>-<version>-x86_64.AppImage` and `-aarch64.AppImage`. Update links to the old names.
- `[hosting.apt]` `origin` and `label` moved to `[bucket]`. They now name the RPM and Alpine repositories too.
- `cf_purge_cache.py` is removed, with no replacement. Repository indexes and `.latest` files are uploaded with `Cache-Control: no-cache`, so a publish needs no purge. Delete `CF_API_TOKEN`, `CF_ZONE_ID`, `CF_BROWSER_TTL`, and `CF_EDGE_TTL`.
- `[hosting.aur]` is removed. Move `maintainer` to `[aur]`, or drop it when it equals `[project].maintainer`. Delete `host` and `ssh_user`.
- Each AUR package has its own table, and the table turns it on:
  - `source_pkgbuild` is `[aur.source] recipe`, and `package_name` is `[aur.source] name`.
  - `git_pkgbuild` is `[aur.git] recipe`, and `git_package` is `[aur.git] name`.
  - The generated `-bin` package is `[aur.bin]`. `binary_package` is its `name`, and `depends` moves into it.
  - `provides` and `conflicts` move into `[aur.git]` and `[aur.bin]`. They now apply to that package only.
- `R2_REGION` is `AWS_DEFAULT_REGION`. Storage also reads `AWS_PROFILE` and `~/.aws`, and `AWS_ENDPOINT_URL` is optional, so AWS S3 works without it.
- Versions start with a digit. Remove a leading `v` from the version file. `[github].tag` adds it.
- `[github] tag`, `[build] platforms`, and `[bucket] origin` have no default. Set `tag = "v{version}"`. Set `platforms` when the file declares `[deb]`, `[rpm]`, `[apk]`, `[archive]`, or `[appimage]`. The old default was `["linux/amd64"]`. Set `origin` when the file declares a repository. The old default was `project.id`.
- `~` is not allowed in versions. Write pre-releases as `2.3.4-rc1`.
- `[homebrew.archives]` keys name the OS: `x86_64`, `arm64`, and `universal` are `macos_amd64`, `macos_arm64`, and `macos`. Before, Homebrew on Linux installed the macOS archive. Add `linux = "archive"` to support it.
- `[package.appimage]` is `[appimage]`, which turns on the AppImage build. `[[package.lint.overrides]]` is `[[lint.overrides]]`. `[package]` is removed.
- `[docker].platforms` defaults to `[build].platforms`, not `linux/amd64`. Set it to keep an amd64-only image.
- Artifact names starting with `deb`, `rpm`, `apk`, `archive`, `appimage`, `install_script`, or `tar` are reserved. Rename those `[artifacts.<name>]` sections.

### Added

- `[apk]` and `[apk.repository]` build and publish a signed Alpine repository. The install script uses it on Alpine.
- `yesb publish` prints each object as it lands, with an upload progress bar on a terminal.
- `yesb check` also checks the Buildx platforms and the signing keys in `GPG_KEY_ID` and `APK_PRIVATE_KEY_FILE`. It warns when a key is unset.
- `yesb init` writes `release.toml` from a few questions, or from flags with `--yes`.
- `yesb config` prints `release.toml` with every default written in, marked `# default`.
- `yesb publish github`.
- `history = "bucket"` or `"github"` in a repository keeps old versions installable. `[apk.repository]` takes `"bucket"` only. Without `history`, a repository lists only the current version, as the submodule's did.
- `yesb ci init`.
- Pre-releases such as `2.3.4-rc1` sort before `2.3.4` in apt, dnf, and pacman. AUR `[aur.source]` recipes can pin `#tag=v${_version}`.
- APT and RPM repositories also publish the key as `pubkey.asc`, and RPM repositories publish `<origin>.repo`. `pubkey.gpg` stays. No action needed.
- `yesb plan` blocks when projects sharing a repository use different `origin` or `label`.
- `[install_script]`: `yesb build` writes `dist/<project.id>-install.sh`, a `curl | sh` installer. List `install_script` in `[bucket] artifacts` or `[github] artifacts` to publish it.
- `yesb publish bucket` writes `<prefix>/<project.id>.latest`.
- `yesb lint`: lintian, rpmlint, namcap.
- Reproducible debs, RPMs, and archives.
- Maintainer scripts and more package relationships.
- Debs and RPMs build in the helper images without emulation, so arm64 packaging no longer needs QEMU.
- RPMs require the libraries their binaries link. Library entries in `[rpm].requires`, such as `glibc`, can go.

### Fixed

- RPM builds with man page assets.
- namcap warning on `-bin` downloads.
- Package files owned by `root:root`.
