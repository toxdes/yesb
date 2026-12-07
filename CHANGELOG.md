# Changelog

## Unreleased

### Breaking

- yesb is a PyPI package: `uvx yesb@<version>`. Submodule scripts are removed.
- `release.toml` starts with `yesb = "<version>"`. Unknown keys are errors.
- Packaging stages run `COPY --from=yesb / /yesb/` and `python3 /yesb/package.py`.
- `--dry-run` is `yesb plan`. `yesb publish` needs targets or `--all`.
- `[[release.artifacts]]` is `[artifacts.<id>]` plus `[direct].artifacts`.
- AUR and Homebrew download from `[downloads].from`. `[[homebrew.archives]]` is `[homebrew.archives]`.
- `[aur].binary = true` publishes `-bin`.
- Per-format asset lists are one `[[package.assets]]`, with optional `formats`.
- `[hosting.apt]` and `[hosting.rpm]` turn on those targets and hold `prefix`.
- Helper images are required, pinned by digest, and built from the same yesb version.
- `yesb build` signs RPMs. Set `GPG_KEY_ID` for the build.
- `[deb].architectures` and `[hosting.signing]` are removed.
- `R2_REGION` is `AWS_DEFAULT_REGION`. Storage also reads `AWS_PROFILE` and `~/.aws`, and `AWS_ENDPOINT_URL` is optional, so AWS S3 works without it.

### Added

- `yesb publish github`.
- `history = "direct"` or `"github"` keeps old apt and rpm versions installable.
- `yesb ci init`.
- `[install]`: `yesb build` writes `dist/install`, a `curl | sh` installer.
- `yesb publish direct` writes `<release_prefix>/<project.id>.latest`.
- `yesb lint`: lintian, rpmlint, namcap.
- Reproducible debs, RPMs, and archives.
- Directory assets, maintainer scripts, and more package relationships.

### Fixed

- RPM builds with man page assets.
- namcap warning on `-bin` downloads.
- Package files owned by `root:root`.
