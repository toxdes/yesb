# yesb

Build deb, rpm, apk, archive, and AppImage packages in Docker. Publish them to
a bucket, GitHub releases, APT, RPM, and Alpine repositories, the AUR,
Homebrew, and Docker registries.

## Quick start

```sh
uvx yesb@0.3.3 init                    # asks a few questions, writes release.toml
```

`yesb init --yes` takes answers from flags, for scripts and agents. Ctrl-C
writes nothing. In a project that has `release.toml`, its values become the
defaults, and replacing it needs a yes or `--force`.

A written `release.toml`:

```toml
yesb = "0.3.3"

[project]
id = "<app_name>"
version_file = "VERSION"
maintainer = "Your Name <you@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64", "linux/arm64"]

# What yesb builds

[packages.<app_name>]
description = "A short package description"
stage = "<app_name>"

[packages.<app_name>.deb]

[packages.<app_name>.archive]

# Where files are published

[bucket]
url = "https://packages.example.com"
origin = "<app_name>"
artifacts = ["archive"]

# Where users install from

[repositories.apt]
from = "bucket"
```

The package's `stage` holds the files to install, at their installed paths:

```dockerfile
FROM scratch AS <app_name>
COPY --from=app /app/<app_name> /usr/bin/<app_name>
```

A project that ships several packages, such as a tool and its server, adds a
`[packages.<name>]` table for each. One publish puts them all in each
repository.

Release:

```sh
yesb check
yesb build                             # writes dist/
yesb lint
yesb serve apt                         # prints docker commands for an install test
yesb --env .env plan --all             # exit 0: no changes, 2: changes, 1: blocked
yesb --env .env publish --all
```

```text
apt
  + apt/pool/main/m/myapp/myapp_1.2.4_amd64.deb
  - apt/pool/main/m/myapp/myapp_1.2.3_amd64.deb
aur
  ~ myapp-bin 1.2.3 -> 1.2.4
```

Every key is in the [`release.toml` reference](skills/yesb/references/release-toml.md).
`yesb config` prints `release.toml` with every default written in.

## Targets

| Target | Section | Publishes |
|---|---|---|
| `bucket` | `[bucket]` | files and `.sha256` to S3 or R2 |
| `github` | `[github]` | a release with files and `SHA256SUMS` |
| `apt` | `[repositories.apt]` | a signed APT repository in the bucket |
| `rpm` | `[repositories.rpm]` | a signed RPM repository in the bucket |
| `apk` | `[repositories.apk]` | a signed Alpine repository in the bucket |
| `docker` | `[docker]` | `<image>:<version>` |
| `aur` | `[packages.<app_name>.aur]` | `<app_name>`, `<app_name>-git`, `<app_name>-bin` recipes |
| `homebrew` | `[packages.<app_name>.homebrew]` | `Formula/<app_name>.rb` |

Published files never change. To publish again, bump the version.

## Old versions

In a shared RPM repository, upgrade every publisher to 0.3.3 or later.
Earlier publishers can drop another project's GitHub history from the index.
If entries are already missing, keep a copy of the last complete index for recovery.

Repositories list only the current version. To keep older ones:

```toml
[repositories.apt]
from = "bucket"
history = "github"                     # or "bucket"
```

GitHub history uses the repository name from `[github] repository`, even
when it differs from the package name. For projects sharing one GitHub owner,
replace `OWNER` in this example and adjust the repository prefixes as needed.

```nginx
rewrite ^/apt/pool/gh/([^/]+)/([^/]+)/([^/]+[.]deb)$ https://github.com/OWNER/$1/releases/download/$2/$3 redirect;
rewrite ^/rpm/gh/([^/]+)/([^/]+)/([^/]+[.]rpm)$ https://github.com/OWNER/$1/releases/download/$2/$3 redirect;
```

Keep redirects for older `gh/<tag>/<file>` entries while those entries remain
indexed. New entries use `gh/<repo>/<tag>/<file>`. Pass `GH_TOKEN` or `GITHUB_TOKEN` to each
publisher using GitHub history. An existing index only retains older entries
whose original packages match the GitHub asset digests. Uploading assets alone
does not recreate missing entries.

### Preview missing index entries

Run from a yesb checkout with yesb installed in the active environment.
Use a trusted project configuration, Docker, authenticated GitHub CLI, curl
and the local RPM signing identity. The preview verifies signatures without
signing. Supply a directory of reviewed packages and a JSON object mapping
each filename to its SHA-256 hex digest.

```sh
python3 scripts/migrations/preview_history.py \
  --config /path/to/project/release.toml --packages packages \
  --digests digests.json --rpm-fingerprint "$RPM_FINGERPRINT" \
  --version 1.2.3 --version 1.2.4 --output preview
```

The configured version must be current and is included automatically. This
supports stable X.Y.Z tags with the configured naming template and RPM release
1. Both formats must be available for all configured architectures. The tool
checks GitHub digests, reads the live shared indexes and builds unsigned local
previews. It never publishes. Do not upload these snapshots directly. A live
import must refresh shared metadata under the repository lock, verify redirects
and sign each index with its own key.

## Backfill existing GitHub releases

Run [backfill_github.py](scripts/migrations/backfill_github.py) from a checkout
of the project being migrated. Use Python 3.11+, Git, curl and an authenticated
GitHub CLI. Fetch the tags you want to inspect first. The script defaults to
the GitHub repository named by `origin`. Use `--repo OWNER/REPO` to override it.

```sh
script=/path/to/yesb/scripts/migrations/backfill_github.py
python3 "$script" --all-tags --json > report.json
python3 "$script" --tag v1.2.3 --tag v1.2.4
python3 "$script" --tag v1.2.3 --apply
```

Only run this on trusted tags. Each local stable `vX.Y.Z` tag supplies its
own legacy `release.toml`, download host and versioned artifact names. A dry
run downloads the files and checks their SHA-256 sidecars. This checks
integrity against the same host, not independent provenance.

Optionally pass `--notes-dir DIR` on both runs to replace each selected release
body with the contents of `DIR/vX.Y.Z.md`. Supply nonempty UTF-8 Markdown for
each tag. Review the full diffs, including any credits or links being removed.
Without this option, descriptions stay unchanged.

Review the report before adding `--apply`. It uploads only missing assets to
existing editable releases and checks GitHub's returned digests before
applying notes. It never rebuilds packages, creates tags or replaces files.
An unavailable digest, mismatched commit, missing manifest or failed download
blocks that tag. Other selected tags continue, including with `--all-tags --apply`.
Exit status 1 means at least one tag was blocked. After a partial upload,
retry the dry run. To explicitly omit a known unavailable file, repeat
`--exclude v1.2.3:tool-1.2.3.zip` as needed on both runs.

### Recover legacy Linux packages locally

Use [recover_packages.py](scripts/migrations/recover_packages.py) for trusted
legacy tags with a yesb submodule and a single executable in each Linux tarball.
Keep the yesb checkout’s Git history available. Build the two local packaging
images from the yesb root (ARM64 requires a native builder or emulation).

```sh
docker build --platform linux/amd64 -t yesb-recovery:amd64 - < scripts/migrations/Dockerfile.recovery
docker build --platform linux/arm64 -t yesb-recovery:arm64 - < scripts/migrations/Dockerfile.recovery
```

In the project checkout, supply a reviewed backfill JSON report, the downloaded
archives and any original packages. Prefer originals. Supply both package
formats per architecture and a JSON map of filenames to SHA-256 hex digests
from verified repository metadata. Omit `--originals` only for missing packages.

```sh
python3 /path/to/yesb/scripts/migrations/recover_packages.py \
  --report preview.json --inputs downloads --originals originals.json \
  --tag v1.2.3 --tag v1.2.4 --output recovery
```

The tool checks tag commits, archive digests and ELF architecture. It runs
the tagged packaging code in offline containers, checks package metadata and
compares both packaged executables with the archive. Each run needs a new
output directory. Only a completed run produces the top-level report.
Reconstructed packages have new checksums. Verify signatures on originals,
test installation and sign rebuilt RPMs separately before publishing.
The tool never signs, uploads or updates repository indexes.

## Install script

```toml
[packages.<app_name>.install_script]
from = "bucket"                        # where the archive fallback downloads

[bucket]
artifacts = ["archive", "install_script"]
```

`yesb build` writes `dist/<app_name>-install.sh`. Then:

```sh
curl -fsSL https://packages.example.com/releases/<app_name>-install.sh | sh
curl -fsSL https://packages.example.com/releases/<app_name>-install.sh | MYAPP_VERSION=1.2.3 sh
```

It uses the APT repo, then the RPM repo (dnf, yum, or zypper), then the Alpine
repo, then the archive. Archives install to `/usr/local`, or `~/.local`
without root. Commands run as root are printed first.

## CI

```sh
yesb ci init                           # writes .github/workflows/release.yml
```

It prints the secrets to set. If your release makes files after `yesb build`,
add that step to the workflow between `build` and `lint`. To read secrets from
a GitHub environment, add `environment: <name>` to the `release` job.

## Helper images

yesb runs distro tools in images with no network or credentials. GPG keys
stay on the host. Each yesb version names its own images by digest.

To use your own image, build it from the same yesb version and set it in
`[helper_images]`:

```sh
docker buildx build --platform linux/amd64,linux/arm64 --push \
    -f docker/apt-helper.Dockerfile -t docker.io/<owner>/yesb-apt-helper:0.3.3 .
```

The same applies to `rpm-helper` and `aur-helper`. yesb refuses an apt or rpm
image whose helper code differs from its own.

## Environment

| Variable | Used by |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL`, `AWS_BUCKET` | `bucket`, `apt`, `rpm`, `apk` |
| `AWS_REGION` | storage region: required for AWS S3; unset for R2 (`auto`) |
| `AWS_PROFILE` | instead of the key variables |
| `GPG_KEY_ID`, `GPG_PASSPHRASE` | `build` (RPMs), `apt`, `rpm` |
| `APK_PRIVATE_KEY_FILE` | `build` (apks), `apk` |
| `GH_TOKEN` or `GITHUB_TOKEN` | `github` |

## Agent skill

```sh
npx skills add toxdes/yesb
```

## License

MIT
