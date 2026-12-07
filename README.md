# yesb

Build deb, rpm, apk, tar, and AppImage packages in Docker. Publish them to
direct downloads, GitHub releases, APT, RPM, and Alpine repositories, the AUR,
Homebrew, and Docker registries.

## Quick start

```sh
uvx yesb@0.1.0 init                    # asks a few questions, writes release.toml
```

`yesb init --yes` takes answers from flags, for scripts and agents. Ctrl-C
writes nothing. In a project that has `release.toml`, its values become the
defaults, and replacing it needs a yes or `--force`.

A written `release.toml`:

```toml
yesb = "0.1.0"

[project]
id = "myapp"
description = "A short package description"
version_file = "VERSION"
maintainer = "Your Name <you@example.com>"
license = "MIT"

[build]
platforms = ["linux/amd64", "linux/arm64"]

[deb]

[direct]
artifacts = ["tar.amd64", "tar.arm64"]

[hosting]
public_base_url = "https://packages.example.com"

[hosting.apt]
```

The Dockerfile's last stage holds the files to install, at their installed
paths:

```dockerfile
FROM scratch
COPY --from=app /app/myapp /usr/bin/myapp
```

Release:

```sh
yesb check
yesb build                             # writes dist/
yesb lint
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

## Targets

| Target | Section | Publishes |
|---|---|---|
| `direct` | `[direct]` | files and `.sha256` to S3 or R2 |
| `github` | `[github]` | a release with files and `SHA256SUMS` |
| `apt` | `[hosting.apt]` | a signed APT repository |
| `rpm` | `[hosting.rpm]` | a signed RPM repository |
| `apk` | `[hosting.apk]` | a signed Alpine repository |
| `docker` | `[docker]` | `<image>:<version>` |
| `aur` | `[aur]` | `myapp`, `myapp-git`, `myapp-bin` recipes |
| `homebrew` | `[homebrew]` | `Formula/myapp.rb` |

Published files never change. To publish again, bump the version.

## Old versions

APT and RPM repositories list only the current version. To keep older ones:

```toml
[hosting.apt]
history = "github"                     # or "direct"
```

`"github"` needs this redirect:

```nginx
location /apt/pool/gh/ {
    rewrite ^/apt/pool/gh/(.*)$ https://github.com/yourorg/myapp/releases/download/$1 redirect;
}
```

## Install script

```toml
[install]                              # yesb build writes dist/install
```

Serve `dist/install` from your site, then:

```sh
curl -fsSL https://myapp.example.com/install | sh
curl -fsSL https://myapp.example.com/install | MYAPP_VERSION=1.2.3 sh
```

It uses the APT repo, then the RPM repo (dnf, yum, or zypper), then
`tar.<arch>`. Tarballs install to `/usr/local`, or `~/.local` without root.
Commands run as root are printed first.

## CI

```sh
yesb ci init                           # writes .github/workflows/release.yml
```

It prints the secrets to set.

## Helper images

yesb runs distro tools in images with no network or credentials. GPG keys
stay on the host. Each yesb version names its own images by digest.

To use your own image, build it from the same yesb version and set
`helper_image`:

```sh
docker buildx build --platform linux/amd64,linux/arm64 --push \
    -f docker/apt-helper.Dockerfile -t docker.io/yourorg/yesb-apt-helper:2.0.0 .
```

The same applies to `rpm-helper` and `aur-helper`. yesb refuses an apt or rpm
image whose helper code differs from its own.

## Environment

| Variable | Used by |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL`, `AWS_BUCKET` | `direct`, `apt`, `rpm`, `apk` |
| `AWS_DEFAULT_REGION` | storage region, default `auto` |
| `AWS_PROFILE` | instead of the key variables |
| `GPG_KEY_ID`, `GPG_PASSPHRASE` | `build` (RPMs), `apt`, `rpm` |
| `APK_PRIVATE_KEY_FILE` | `build` (apks), `apk` |
| `GH_TOKEN` or `GITHUB_TOKEN` | `github` |
| `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ZONE_ID` | `cache purge`, `cache ttl` |

## Agent skill

```sh
npx skills add toxdes/yesb
```

## License

MIT
