# Changelog

## Unreleased

### Added

- `yesb serve --port`. Without it, `serve` takes the first free port from 8080.

### Fixed

- `plan` and `publish` of an RPM repository crashed with `'frozenset' object has no attribute 'add'`.
- `yesb serve` listens on localhost only.

## 0.2.0

### Breaking

- yesb is a PyPI package: `uvx yesb@<version>`. Submodule scripts are removed.
- `release.toml` starts with `yesb = "<version>"`. Unknown keys are errors.
- yesb builds the deb, RPM, and tar from the files in the Dockerfile's last stage. Replace the packaging stage with a last stage that copies the binary to `/usr/bin/<binary>` and each `[[package.assets]]` `source` to its `dest`. For `mode`, set modes in an earlier stage with `install -Dm644 <source> /out/<dest>`, then `COPY --from=<stage> /out/ /`. Avoid `COPY --chmod`: it also gives the directories it creates the file's mode, and the build fails with `permission denied`. Then delete `[package].binary` and `[[package.assets]]`. An asset limited by `formats` now ships in every format, except that debs leave out `/usr/share/licenses`. Where formats put one file at different paths, keep one path.
- AppImages build from a Dockerfile stage named `appimage` that runs `python3 /yesb/appimage.py`. `[appimage]` takes installed paths, plus `binary`. `INCLUDE_APPIMAGE` is no longer passed.
- `--dry-run` is `yesb plan`. `yesb publish` needs targets or `--all`.
- `release.toml` reads in three blocks: what yesb builds, where files are published, and where users install from. Every name a value uses is a section in the same file. An unknown name is an error that lists the names the file defines.
- `[[release.artifacts]]` is `[artifacts.<name>]`. Built files are named by their section: `deb`, `rpm`, `apk`, `archive`, and `appimage`. List names in `[bucket] artifacts` or `[github] artifacts` to publish them.
- `yesb build` builds only those formats and replaces `dist/`. Give each other `[artifacts.<name>]`, such as a macOS or Windows build, a `source`, or put its file in `dist/` after `yesb build`.
- `[hosting]` is `[bucket]`. `public_base_url` is `url`, and `release_prefix` is `prefix`.
- `[hosting.apt]` is `[deb.repository]`, and `[hosting.rpm]` is `[rpm.repository]`. Each needs `from = "bucket"` and turns on its target. `apt_prefix` and `rpm_prefix` are `prefix` in the repository.
- `[aur.bin]` and `[homebrew]` need `from = "bucket"` or `from = "github"`, where they download archives. `[[homebrew.archives]]` is `[homebrew.archives]`, and its `url` is removed.
- Helper images moved to `[helper_images]`: `[deb] helper_image` is `apt`, `[rpm] helper_image` is `rpm`, and `[aur] srcinfo_helper_image` is `aur`. Delete them to use the images each yesb version names. yesb refuses an apt or rpm helper image whose helper code differs from its own.
- `yesb build` signs RPMs. Set `GPG_KEY_ID` for the build.
- `[deb].architectures` and `[hosting.signing]` are removed.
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
- `history = "bucket"` or `"github"` in a repository keeps old versions installable. `[apk.repository]` takes `"bucket"` only.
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
