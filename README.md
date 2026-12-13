# yesb

Build deb, rpm, apk, archive, and AppImage packages in Docker. Publish them to
a bucket, GitHub releases, APT, RPM, and Alpine repositories, the AUR,
Homebrew, and Docker registries.

## Quick start

```sh
uvx yesb@0.3.1 init                    # asks a few questions, writes release.toml
```

`yesb init --yes` takes answers from flags, for scripts and agents. Ctrl-C
writes nothing. In a project that has `release.toml`, its values become the
defaults, and replacing it needs a yes or `--force`.

A written `release.toml`:

```toml
yesb = "0.3.1"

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

Repositories list only the current version. To keep older ones:

```toml
[repositories.apt]
from = "bucket"
history = "github"                     # or "bucket"
```

`"github"` needs this redirect:

```nginx
location /apt/pool/gh/ {
    rewrite ^/apt/pool/gh/(.*)$ https://github.com/<owner>/<repo>/releases/download/$1 redirect;
}
```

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
    -f docker/apt-helper.Dockerfile -t docker.io/<owner>/yesb-apt-helper:0.3.1 .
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
