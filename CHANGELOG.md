# Changelog

## Unreleased

### Breaking

- yesb is a PyPI package: `uvx yesb@<version>`. Submodule scripts are removed.
- `release.toml` starts with `yesb = "<version>"`. Unknown keys are errors.
- yesb builds the deb, RPM, and tar from the files in the Dockerfile's last stage. Replace the packaging stage with a last stage that copies the binary to `/usr/bin/<binary>` and each `[[package.assets]]` `source` to its `dest`. Use `COPY --chmod` for `mode`. Then delete `[package].binary` and `[[package.assets]]`. An asset limited by `formats` now ships in every format, except that debs leave out `/usr/share/licenses`.
- AppImages build from a Dockerfile stage named `appimage` that runs `python3 /yesb/appimage.py`. `[package.appimage]` takes installed paths, plus `binary`. `INCLUDE_APPIMAGE` is no longer passed.
- `--dry-run` is `yesb plan`. `yesb publish` needs targets or `--all`.
- `[[release.artifacts]]` is `[artifacts.<id>]` plus `[direct].artifacts`.
- AUR and Homebrew download from `[downloads].from`. `[[homebrew.archives]]` is `[homebrew.archives]`.
- `[aur].binary = true` publishes `-bin`.
- `[hosting.apt]` and `[hosting.rpm]` turn on those targets and hold `prefix`.
- yesb refuses an apt or rpm helper image whose helper code differs from its own. Delete `helper_image` and `srcinfo_helper_image` to use the images each yesb version names.
- `yesb build` signs RPMs. Set `GPG_KEY_ID` for the build.
- `[deb].architectures` and `[hosting.signing]` are removed.
- `tar.<arch>` files are named `<id>_<version>_linux_<arch>.tar.gz`. Update links to the old names.
- AppImages are named `<id>-<version>-x86_64.AppImage` and `-aarch64.AppImage`. Update links to the old names.
- `[hosting.apt]` `origin` and `label` moved to `[hosting]`. They now name the RPM repository too.
- `CF_API_TOKEN`, `CF_ZONE_ID`, `CF_BROWSER_TTL`, and `CF_EDGE_TTL` are `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ZONE_ID`, `CLOUDFLARE_BROWSER_TTL`, and `CLOUDFLARE_EDGE_TTL`.
- `[hosting.aur]` is removed. Move `maintainer` to `[aur]`, or drop it when it equals `[project].maintainer`. Delete `host` and `ssh_user`.
- `[aur]` `source_pkgbuild` is `source` and `git_pkgbuild` is `git`.
- `R2_REGION` is `AWS_DEFAULT_REGION`. Storage also reads `AWS_PROFILE` and `~/.aws`, and `AWS_ENDPOINT_URL` is optional, so AWS S3 works without it.
- Versions start with a digit. Remove a leading `v` from the version file. `[github].tag` adds it.
- `~` is not allowed in versions. Write pre-releases as `2.3.4-rc1`.
- Artifact IDs starting with `apk` are reserved. Rename `[artifacts.apk...]`.

### Added

- `[apk]` and `[hosting.apk]` build and publish a signed Alpine repository. The install script uses it on Alpine.
- `yesb init` writes `release.toml` from a few questions, or from flags with `--yes`.
- `yesb publish github`.
- `history = "direct"` or `"github"` keeps old apt and rpm versions installable.
- `yesb ci init`.
- `[github].tag` defaults to `v{version}`.
- Pre-releases such as `2.3.4-rc1` sort before `2.3.4` in apt, dnf, and pacman. AUR `source` recipes can pin `#tag=v${_version}`.
- `[downloads]` is optional when only one of `[direct]` and `[github]` exists.
- APT and RPM repositories also publish the key as `pubkey.asc`, and RPM repositories publish `<origin>.repo`. `pubkey.gpg` stays. No action needed.
- `yesb plan` blocks when projects sharing a repository use different `origin` or `label`.
- `[install]`: `yesb build` writes `dist/install`, a `curl | sh` installer.
- `yesb publish direct` writes `<release_prefix>/<project.id>.latest`.
- `yesb lint`: lintian, rpmlint, namcap.
- Reproducible debs, RPMs, and archives.
- Maintainer scripts and more package relationships.
- Debs and RPMs build in the helper images without emulation, so arm64 packaging no longer needs QEMU.
- RPMs require the libraries their binaries link. Library entries in `[rpm].requires`, such as `glibc`, can go.

### Fixed

- RPM builds with man page assets.
- namcap warning on `-bin` downloads.
- Package files owned by `root:root`.
